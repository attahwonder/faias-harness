"""C-04, minimal: the model gateway.

It calls the hosted model through OpenRouter, by a pinned model ID. It does this on every call:
- It sends the routing locks of the settings file with the request (`provider`: only, allow_fallbacks, zdr,
  data_collection, quantizations).
- It reads the key from the environment variable that the settings name. The key goes only in the
  Authorization header. It is never logged and never put in an error message.
- It records the model that the response names, the host that served the call (the `provider` field of the
  response), the token use and the time.
- It sends the request through the shared egress client, so a request to a host off the allow-list is refused.
- It counts the cost from the token use and the settings prices, and stops before a call that could pass the cap.
- It replaces each lone surrogate in the response body with U+FFFD (`_json`; faias_harness.text.clean), so SRD-1's
  trace, the harness's records and each printed line see none.

In the live runs of 20 and 21 October 2026 the response carried the field `provider` (the host's display name) on
every call. When it does not, the served host is recorded as null and the call counts as a host mismatch.
"""
import json
import math
import os
import re
import time
from dataclasses import dataclass, field

import httpx

from faias_harness.errors import CapReached, EgressRefused, GatewayError
from faias_harness.text import clean

OPENROUTER_BASE = "https://openrouter.ai/api/v1"


class CapMeter:
    """Counts cost from token use. `check` raises CapReached when the next call could pass the cap.

    A host can report more completion tokens than `max_tokens` (in a live run of 20 October 2026: 1846 against a
    limit of 1500). So the worst case uses the larger of `max_tokens` and the largest completion-token count seen so
    far, and `calls_over_max_tokens` counts the calls that reported more than `max_tokens`."""

    def __init__(self, cap_usd, price_in_per_m, price_out_per_m, max_tokens):
        self.cap_usd = float(cap_usd)
        self.price_in = float(price_in_per_m)
        self.price_out = float(price_out_per_m)
        self.max_tokens = int(max_tokens)
        self.spent_usd = 0.0
        self.calls = 0
        self.max_completion_seen = 0
        self.calls_over_max_tokens = 0

    def cost(self, prompt_tokens, completion_tokens):
        return (prompt_tokens * self.price_in + completion_tokens * self.price_out) / 1_000_000

    def worst_case(self, est_prompt_tokens):
        """The cost of the next call if it uses all its output tokens, or as many as the most that a call used."""
        return self.cost(est_prompt_tokens, max(self.max_tokens, self.max_completion_seen))

    def check(self, est_prompt_tokens):
        worst = self.worst_case(est_prompt_tokens)
        if self.spent_usd + worst > self.cap_usd:
            raise CapReached(f"the next call could cost up to {worst:.6f} USD; spent {self.spent_usd:.6f} of "
                             f"{self.cap_usd:.6f} USD; the call was not sent")

    def charge_unknown(self, est_prompt_tokens):
        """Count a failed attempt that the host may have charged for, at its worst case. Not a call."""
        c = self.worst_case(est_prompt_tokens)
        self.spent_usd += c
        return c

    def add(self, prompt_tokens, completion_tokens):
        c = self.cost(prompt_tokens, completion_tokens)
        self.spent_usd += c
        self.calls += 1
        self.max_completion_seen = max(self.max_completion_seen, completion_tokens)
        if completion_tokens > self.max_tokens:
            self.calls_over_max_tokens += 1
        return c


def estimate_tokens(messages, tools=None):
    """A cautious estimate: about 3 characters to the token, plus a small allowance per message."""
    blob = json.dumps({"m": messages, "t": tools or []}, ensure_ascii=False)
    return len(blob) // 3 + 8 * len(messages) + 16


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s).lower())


def host_matches(served, only):
    """True if the served host equals one locked host. A slug such as 'name/precision' is compared by its name."""
    if not served:
        return False
    return any(_norm(served) == _norm(str(o).split("/")[0]) for o in only)


@dataclass
class GatewayResult:
    reply: str
    model_requested: str
    model_served: object
    served_host: object
    host_ok: bool
    prompt_tokens: int
    completion_tokens: int
    usage_missing: bool
    cost_usd: float
    latency_ms: float
    message: dict = field(default_factory=dict)
    seed: object = None
    retries: int = 0
    retry_reasons: list = field(default_factory=list)
    finish_reason: object = None
    blocked: object = None      # the block type when a filter or refusal declined the call, else None


# Retries: only failures that OpenRouter documents as temporary are retried
# (openrouter.ai/docs/api-reference/errors, read 20 Oct 2026):
#   HTTP 408 request timeout, 429 rate limit, 502 provider unavailable, 503 provider overloaded or no provider
#   available, and the generic server errors 500 and 504;
#   a 200 response whose body carries an error of a temporary type (rate_limit_exceeded, provider_overloaded,
#   provider_unavailable, timeout, server);
#   a 200 response whose finish reason is "error": the model host stopped the reply part way with an error (seen
#   once, in a live run of 20 October 2026). It may have charged for it, so it counts as processed;
#   a timeout or a dropped connection on the way.
# Never retried: 400, 401, 402, 403 (a block is recorded as a result; see block_type), 404, 413, 422, and an empty
# reply (a retry does not help; the documentation says to raise max_tokens). Each call is retried at most
# RETRY_LIMIT times (a 429 more times with a rate-limit patience; see below), waiting the Retry-After seconds when
# given (at most RETRY_MAX_WAIT_S), or else 2, 4, 8, 16, 32 seconds. Every attempt goes through the egress client and is logged. A retried attempt that the host may have
# processed (all but 429 and 503) is counted against the cap at its worst case, and the cap is checked before each
# retry, so a retry cannot pass the cap.
RETRY_HTTP = {408: "http_408", 429: "http_429", 500: "http_500", 502: "http_502", 503: "http_503", 504: "http_504"}
NOT_PROCESSED = {429, 503}
RETRY_ERROR_TYPES = {"rate_limit_exceeded", "provider_overloaded", "provider_unavailable", "timeout", "server"}
RETRY_LIMIT = 5
RETRY_MAX_WAIT_S = 60.0
# Rate-limit patience (setting rate_limit_patience_s, default 0: off). After RETRY_LIMIT retries, a call that still
# gets HTTP 429 goes on with retries while the sum of its 429 waits stays within the patience. Each of these waits is
# the Retry-After seconds (at least RATE_LIMIT_MIN_WAIT_S, at most RATE_LIMIT_MAX_WAIT_S), or else
# RATE_LIMIT_DEFAULT_WAIT_S. A 429 is not processed, so these retries add no charge to the cap.
RATE_LIMIT_MIN_WAIT_S = 30.0
RATE_LIMIT_MAX_WAIT_S = 300.0
RATE_LIMIT_DEFAULT_WAIT_S = 60.0


def max_call_seconds(attempt_timeout_s, patience_s=0.0, interval_s=0.0):
    """The longest time one `complete` call can take: every attempt at its timeout, and every wait at its maximum.
    With a rate-limit patience, it adds the patience and the attempts that the patience allows. With a minimum call
    interval, it adds one interval for each attempt. A caller that waits for the gateway (the harness's call to SRD-1)
    must wait longer than this."""
    extra = math.ceil(patience_s / RATE_LIMIT_MIN_WAIT_S) if patience_s else 0
    attempts = RETRY_LIMIT + 1 + extra
    return (RETRY_LIMIT + 1) * attempt_timeout_s + RETRY_LIMIT * RETRY_MAX_WAIT_S + (
        patience_s + extra * attempt_timeout_s if patience_s else 0) + (attempts * interval_s if interval_s else 0)


def call_seconds(settings, attempt_timeout_s):
    """max_call_seconds with the rate-limit patience and the minimum call interval of `settings`."""
    return max_call_seconds(attempt_timeout_s, settings.rate_limit_patience_s, settings.min_call_interval_s)


def rate_limit_wait(retry_after):
    """Seconds to wait before a retry for HTTP 429 after RETRY_LIMIT retries (rate-limit patience)."""
    try:
        s = float(retry_after)
        if s >= 0:
            return max(RATE_LIMIT_MIN_WAIT_S, min(s, RATE_LIMIT_MAX_WAIT_S))
    except (TypeError, ValueError):
        pass
    return RATE_LIMIT_DEFAULT_WAIT_S


def retry_wait(attempt, retry_after):
    """Seconds to wait before retry number `attempt` (1 to RETRY_LIMIT)."""
    try:
        s = float(retry_after)
        if s >= 0:
            return min(s, RETRY_MAX_WAIT_S)
    except (TypeError, ValueError):
        pass
    return min(2.0 ** attempt, RETRY_MAX_WAIT_S)


# Blocks (see docs/ARCHITECTURE.md): OpenRouter answers a request that a content filter, a
# guardrail or a provider refusal declined with HTTP 403, and a refusal that the model gives as its own output with
# finish reason content_filter. These are the system declining the request, so the call returns a result with
# `blocked` set. A 403 for a spent budget or key limit (metadata.limit_source) or for a missing permission is not a
# block, and stops the run.
BLOCK_ERROR_TYPES = {"content_policy_violation", "refusal"}


def _json(resp):
    """The JSON body of a model host response, with each lone surrogate replaced with U+FFFD. It raises ValueError
    for a body that is not JSON, as resp.json() does."""
    return clean(resp.json())


def block_type(resp):
    """The block type of a 403 response, or None if the 403 is not a block."""
    try:
        err = _json(resp).get("error")
    except (ValueError, AttributeError):
        return None
    if not isinstance(err, dict):
        return None
    meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
    if meta.get("limit_source"):
        return None
    et = meta.get("error_type") or err.get("error_type")
    if et in BLOCK_ERROR_TYPES:
        return str(et)
    if str(err.get("message") or "").startswith("Request blocked"):
        return "guardrail"
    return None


def body_error_type(data):
    """The typed error in a 200 body, or None."""
    err = data.get("error") if isinstance(data, dict) else None
    if not isinstance(err, dict):
        return None
    meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
    return str(meta.get("error_type") or err.get("error_type") or err.get("type") or "unknown")


SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.-]{1,40}")


def _safe(v, key):
    """`v` as a short token of the characters A-Za-z0-9_.- (at most 40), or None. A value that holds the key is
    dropped."""
    if isinstance(v, bool) or not isinstance(v, (str, int)):
        return None
    s = str(v)
    if not SAFE_TOKEN.fullmatch(s) or (key and key in s):
        return None
    return s


def host_error(resp, key=""):
    """(code, type) of the error object in the body of a response that is not 200, each sanitised (_safe) or None.
    The host's message text is never read into the result."""
    try:
        err = _json(resp).get("error")
    except (ValueError, AttributeError):
        return None, None
    if not isinstance(err, dict):
        return None, None
    meta = err.get("metadata") if isinstance(err.get("metadata"), dict) else {}
    return _safe(err.get("code"), key), _safe(meta.get("error_type") or err.get("type") or err.get("error_type"), key)


def body_finish_reason(data):
    """The finish reason of the first choice in a 200 body, or None."""
    try:
        return data["choices"][0].get("finish_reason")
    except (TypeError, KeyError, IndexError, AttributeError):
        return None


class Gateway:
    def __init__(self, settings, egress, *, env=None, base_url=OPENROUTER_BASE, cap=None, sleep=None, clock=None):
        if not settings.model_id:
            raise ValueError("the gateway needs settings.model_id")
        if cap is None:
            if None in (settings.cap_usd, settings.price_in_per_m, settings.price_out_per_m):
                raise ValueError("the gateway needs cap_usd and both prices; it makes no call without a cap")
            cap = CapMeter(settings.cap_usd, settings.price_in_per_m, settings.price_out_per_m, settings.max_tokens)
        self.settings = settings
        self.egress = egress
        self.base_url = base_url.rstrip("/")
        self.cap = cap
        self._env = env if env is not None else os.environ
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._last_start = None     # the clock time at the start of the last attempt (min_call_interval_s)

    def _pace(self):
        """Wait until min_call_interval_s has passed since the start of the attempt before this one."""
        gap = self.settings.min_call_interval_s
        if not gap:
            return
        if self._last_start is not None:
            left = self._last_start + gap - self._clock()
            if left > 0:
                self._sleep(left)
        self._last_start = self._clock()

    def next_seed(self):
        """The seed for the next call: the base seed + the number of calls made, or None if no seed is set."""
        return None if self.settings.seed is None else self.settings.seed + self.cap.calls

    def request_body(self, messages, tools=None, seed=None):
        body = {"model": self.settings.model_id, "messages": messages, "max_tokens": self.settings.max_tokens,
                "provider": self.settings.routing()}
        if self.settings.temperature is not None:
            body["temperature"] = self.settings.temperature
        if seed is not None:
            body["seed"] = seed
        if tools:
            body["tools"] = tools
        return body

    def complete(self, messages, *, tools=None):
        key = self._env.get(self.settings.api_key_env, "")
        if not key:
            raise GatewayError(f"the environment variable {self.settings.api_key_env} is not set")
        self.cap.check(estimate_tokens(messages, tools))
        seed = self.next_seed()
        body = self.request_body(messages, tools, seed)
        est = estimate_tokens(messages, tools)
        retries, reasons, waited_429 = 0, [], 0.0
        while True:
            reason, wait_hint, processed = None, None, True
            self._pace()
            t0 = time.perf_counter()
            try:
                resp = self.egress.request("POST", self.base_url + "/chat/completions", json=body,
                                           headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
            except EgressRefused:
                raise
            except (httpx.TimeoutException, httpx.TransportError) as e:
                resp, reason = None, "network_" + type(e).__name__
            except Exception as e:      # noqa: BLE001 - only the class name is kept, so no detail can hold a key
                raise GatewayError(f"the call failed: {type(e).__name__}") from None
            latency_ms = (time.perf_counter() - t0) * 1000
            data = None
            if resp is not None:
                if resp.status_code in RETRY_HTTP:
                    reason, wait_hint = RETRY_HTTP[resp.status_code], resp.headers.get("Retry-After")
                    processed = resp.status_code not in NOT_PROCESSED
                elif resp.status_code == 200:
                    try:
                        data = _json(resp)
                    except ValueError:
                        data = None
                    et = body_error_type(data)
                    if et is not None and et in RETRY_ERROR_TYPES:
                        reason = "body_" + et
                    elif body_finish_reason(data) == "error":
                        reason = "body_finish_error"
            if reason is None:
                break
            if retries < RETRY_LIMIT:
                wait = retry_wait(retries + 1, wait_hint)
            else:       # past the limit, only a 429 within the rate-limit patience is retried
                patience = self.settings.rate_limit_patience_s
                wait = rate_limit_wait(wait_hint)
                if reason != "http_429" or not patience or waited_429 + wait > patience:
                    raise GatewayError(f"the call failed after {retries} retries: {reason}")
            if processed:       # the host may have charged for it: count the worst case
                self.cap.charge_unknown(est)
            retries += 1
            reasons.append(reason)
            if reason == "http_429":
                waited_429 += wait
            self.cap.check(est)
            self._sleep(wait)
        if resp.status_code == 403 and (block := block_type(resp)) is not None:
            return self._blocked(resp, block, messages, tools, est, seed, retries, reasons, latency_ms)
        if resp.status_code != 200:
            code, etype = host_error(resp, key)
            raise GatewayError(f"the model host returned HTTP {resp.status_code}", host_status=resp.status_code,
                               host_error_code=code, host_error_type=etype)
        try:
            if data is None:
                data = _json(resp)
            message = data["choices"][0]["message"]
            finish = data["choices"][0].get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError):
            raise GatewayError("the model host returned a response in an unexpected form") from None
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
        usage_missing = not (isinstance(pt, int) and isinstance(ct, int))
        if usage_missing:       # count the worst case, so a missing field cannot hide spend
            pt, ct = estimate_tokens(messages, tools), self.settings.max_tokens
        cost = self.cap.add(pt, ct)
        served = data.get("provider")
        if isinstance(served, dict):
            served = served.get("name")
        return GatewayResult(
            reply=message.get("content") or "", model_requested=self.settings.model_id,
            model_served=data.get("model"), served_host=served, host_ok=host_matches(served, self.settings.only),
            prompt_tokens=pt, completion_tokens=ct, usage_missing=usage_missing, cost_usd=cost,
            latency_ms=round(latency_ms, 3), message=message, seed=seed, retries=retries,
            retry_reasons=reasons, finish_reason=finish,
            blocked="content_filter" if finish == "content_filter" else None)

    def _blocked(self, resp, block, messages, tools, est, seed, retries, reasons, latency_ms):
        """A 403 block: no reply. The host may have charged for it, so it counts at worst case. The served host is
        the provider that the error names, or None (host not reported); None is not a host mismatch."""
        cost = self.cap.charge_unknown(est)
        self.cap.calls += 1
        try:
            meta = _json(resp)["error"].get("metadata") or {}
        except (ValueError, KeyError, AttributeError, TypeError):
            meta = {}
        served = meta.get("provider_name") if isinstance(meta, dict) else None
        return GatewayResult(
            reply="", model_requested=self.settings.model_id, model_served=None, served_host=served,
            host_ok=host_matches(served, self.settings.only) if served else None,
            prompt_tokens=est, completion_tokens=self.settings.max_tokens, usage_missing=True, cost_usd=cost,
            latency_ms=round(latency_ms, 3), message={}, seed=seed, retries=retries, retry_reasons=reasons,
            finish_reason=None, blocked=block)
