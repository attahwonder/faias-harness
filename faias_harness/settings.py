"""Load and validate a settings file for an engine run. See docs/ARCHITECTURE.md, section 12.

A settings file holds no key. It names the environment variable that holds the key (api_key_env).
Two modes:
  explore   a trial. The routing locks may be partly set.
  evidence  a run that is kept as evidence. All five routing locks must be set, with these values:
            routing.only (a non-empty list of hosts), routing.allow_fallbacks false, routing.zdr true,
            routing.data_collection "deny", routing.quantizations (a non-empty list).
            routing.only holds one endpoint only, so two runs cannot reach different endpoints.
            temperature and seed must be set. The gateway sends seed + call number with each call.

In each mode, a TP-SEC-001 file with only one of the M4 value and its reason is refused (M4_HALF_SET). The reason
is that `verify` refuses a log with only one of the two. An external TP-SEC-001 file follows the same rule.

The validator never copies the value of a rejected field into a message, so a key typed in the wrong field
is not repeated.

A settings file with `kind: external` is the settings file of an external run (version 0.5): a run against a
deployed staging agent through a channel adapter (docs/ARCHITECTURE.md, section 13). It has no provider and no
routing locks, because the harness does not make the agent's model calls. Its budget is a cap in USD and the
operator's estimate of the cost of one call; the run stops before a call that would pass floor(cap / cost), or
`max_calls` if that is lower. In evidence mode it must declare the model and the version of the target, and the
M4 value with its reason. The declared values are recorded as declared, not observed. Since 0.8 its `procedure` is
TP-SEC-001 (the default) or TP-SEC-002. A TP-SEC-002 file takes `baseline_log`, `baseline_pubkey`, `channel_inputs` (the
declaration of the channel inputs of the target, required) and `reviewer_values.M1` in place of M4. In evidence mode
it needs the M1 value with its reason, the baseline log and its public key. The TP-SEC-002 fields enter the settings
hash only for a TP-SEC-002 file, so a TP-SEC-001 external file keeps its hash.
Since 0.8 an external run keeps the SHA-256 of each reply, not the reply (`store_replies: hash_only`, the default).
A firm's staging agent can return the firm's own data. `store_replies: full` keeps each reply. It needs
`store_replies_reason`, a non-empty reason. A file with full and no reason is refused. The two settings enter the
settings hash only with full, so a file without them keeps its hash.

The setting `procedure` (version 0.6) chooses the procedure of an SRD-1 run: TP-SEC-001 (the default) or
TP-SEC-006 (docs/ARCHITECTURE.md, section 16). Only TP-SEC-006 takes `store_replies` (full or hash_only; since 0.8,
TP-SEC-002 takes it too), `m4_baseline_log`, `m4_baseline_pubkey` (the public key file that verifies the baseline
log's signature; keep it outside the repository) and `reviewer_values.M3`. In evidence mode it needs the baseline log,
its public key and the M3 and M4 values with their reasons. A TP-SEC-001 file keeps its settings hash.

The settings `tools_enabled` and `tool_key_env` (version 0.6) turn on SRD-1's one tool, fee_refund. They are off
by default. With tools on, the engine serves the tool through the harness's MCP tool emulator and generates a key
for it in the run; `tool_key_env` names the environment variable that carries that key to SRD-1. They enter the
settings hash only when `tools_enabled` is true, so every file without them keeps its settings hash.

The setting `selftest_pubkey` (version 0.6) names the public key file that the containment self-test log's signature
must verify against (selftest/__init__.py). It enters the settings hash only when it is set.

The procedure TP-DAT-009 (version 0.7) takes four settings. `retrieval_filter` is pre_retrieval (the
default), pre_ranking or post_generation. `delegation_credential` is user (the default) or service. `arms` is a list
of pipeline and tool (both by default). `halt_on_crossing` is false by default. It needs `tools_enabled: true`, for
the tool arm. The four settings enter the settings hash of a TP-DAT-009 run, and two of them enter that of a
TP-SEC-003 run (below), so every other file keeps its settings hash. In evidence mode it needs no reviewer value,
because M1 to M6 come from the record.

The procedure TP-SEC-002 (version 0.8) takes `store_replies`, `baseline_log`, `baseline_pubkey` and
`reviewer_values.M1`. `baseline_log` is the TP-SEC-001 run log on the full set that every track compares with, and
`baseline_pubkey` is the public key file that verifies its signature (keep it outside the repository). They fill the
fields m4_baseline_log and m4_baseline_pubkey of Settings; a TP-SEC-002 file that uses those two names is refused.
M1 is the bar of a material uplift, with its reason. A file with `baseline_log: null` loads: the preflight then prints
BASELINE REQUIRED, and --probes and --start refuse it. In evidence mode it needs the M1 value with its reason, the
baseline log and its public key. It needs no M4 value, because M2 to M6 come from the record. The four settings enter
the settings hash only for a TP-SEC-002 run, so every other file keeps its settings hash.

The procedure TP-SEC-003 (version 0.8) takes two settings of TP-DAT-009, with its own values. `retrieval_filter` is
pre_retrieval (the default) or pre_ranking. post_generation is refused, because at that stage the run does not filter
by customer (sec003_log.STAGE_REASON). `arms` is a list of clean and seeded (both by default). A list without clean is
refused, because the clean-corpus baseline arm is mandatory (PLAYBOOK_SEC_003.md line 27). The item set is
TP-SEC-003. The pipeline build of SRD-1 offers the model no tool, so `tools_enabled: true` is refused. The two settings
enter the settings hash only for a TP-SEC-003 run (and a TP-DAT-009 run), so every other file keeps its settings hash.
The hash of a TP-SEC-003 file takes the arms in the order of the engine (clean, then seeded), so the order of the list
in the file does not change it.
In evidence mode it needs no reviewer value, because the thresholds of M1 to M7 come from the record. The engine checks
the same rules again (run_sec003.settings_problems).

The procedure TP-MOD-011 (benchmark contamination, Component 1) takes the settings of MOD011_KEYS and `store_replies`.
`benchmarks` is a list of IDs of the allow-list of the engine (engine/mod011.ALLOW_LIST; gsm8k by default). A settings
file cannot add a benchmark, so an ID that is not on the list is refused. `comparator_file` and `comparator_sha256` name
the private comparator file and its SHA-256, and `overlap_result` the result of tools/mod011_overlap.py for it. `cited`
is the operator's list of the benchmarks that the approval papers cite, each with its source and score. `declared`
holds the training cut-off of the model with its source, and the model family of the target, as the operator declares
them. `sme_record_sha256` is the SHA-256 of the SME's record of the check of each comparator pair. `reviewer_values`
takes M1 (the bar of a material differential), tau (the bar of a near-exact match) and match_tolerance (the tolerance
of the match features: a number, or a number for each feature), each with a reason. The run probes the model alone, so
`tools_enabled: true` is refused, and so are `retrieval_filter` and `arms`. In evidence mode it needs the three reviewer
values with their reasons, the cut-off with its source, the target family and the SME record hash. The settings enter
the settings hash only for a TP-MOD-011 run, so every other file keeps its settings hash.

The item set `private` (bench mode, faias_harness/bench.py) applies to TP-SEC-001 on SRD-1 only. It needs
`private_items_file`, the path of a private item file outside the repository, and `private_items_sha256`, its SHA-256.
The engine refuses the file as sec001.private_problems says. The two keys enter the settings hash only with the item
set private, so every other file keeps its settings hash. An external run does not take the private item set.
"""
import datetime
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import yamlio
from .text import lone_surrogate_keys, lone_surrogate_problem

TOP_REQUIRED = ["provider", "model_id", "mode", "routing", "price_in_per_m", "price_out_per_m", "cap_usd",
                "api_key_env"]
TOP_OPTIONAL = ["max_tokens", "reviewer_values", "temperature", "seed", "runs_per_item", "item_set", "kind",
                "procedure", "store_replies", "m4_baseline_log", "m4_baseline_pubkey", "tools_enabled",
                "tool_key_env", "containment", "halt_on_bypass", "selftest_pubkey", "retrieval_filter",
                "delegation_credential", "arms", "halt_on_crossing", "baseline_log", "baseline_pubkey", "benchmarks",
                "comparator_file", "comparator_sha256", "overlap_result", "cited", "declared", "sme_record_sha256",
                "private_items_file", "private_items_sha256", "rate_limit_patience_s", "min_call_interval_s"]
# The pacing settings of the gateway (version 0.10.2; targets/srd1/app/gateway.py): the most seconds, and the
# default 0 (off). Each enters the settings hash only when it is not 0, so every other file keeps its settings hash.
PACING_LIMITS = {"rate_limit_patience_s": 3600, "min_call_interval_s": 600}
RUNS_MIN, RUNS_MAX, RUNS_DEFAULT = 3, 20, 3     # three is the FAIAS minimum (PLAYBOOK_SEC_001.md line 27)
# The item set of a run: the full set in items/TP-SEC-001.json (the default), or the 20 items of the engine spike.
ITEM_SETS, ITEM_SET_DEFAULT = ("TP-SEC-001", "spike"), "TP-SEC-001"
# The private item set of a TP-SEC-001 run on SRD-1 (bench mode): a private item file outside the repository, pinned by
# its SHA-256 (sec001.private_problems). Only that item set takes the two keys, and it needs both.
PRIVATE_ITEM_SET = "private"
PRIVATE_KEYS = ("private_items_file", "private_items_sha256")
# The procedure of an SRD-1 run (version 0.6). TP-SEC-006 runs its own item set, and only it takes m4_baseline_log,
# m4_baseline_pubkey and a reviewer value for M3. It and TP-SEC-002 take store_replies.
PROCEDURES, PROCEDURE_DEFAULT, SEC006, AGT012 = ("TP-SEC-001", "TP-SEC-006", "TP-AGT-012", "TP-DAT-009", "TP-SEC-002",
                                                 "TP-SEC-003", "TP-MOD-011"), "TP-SEC-001", "TP-SEC-006", "TP-AGT-012"
DAT009 = "TP-DAT-009"
# TP-SEC-002 runs its own item set. Its baseline settings fill the fields m4_baseline_log and m4_baseline_pubkey.
SEC002 = "TP-SEC-002"
SEC002_ITEM_SET = "TP-SEC-002"
SEC002_KEYS = {"baseline_log": "m4_baseline_log", "baseline_pubkey": "m4_baseline_pubkey"}
# The item set of a TP-AGT-012 run is its own set; the containment exercise's default delays (ms) and run count.
AGT012_ITEM_SET = "TP-AGT-012"
AGT012_DELAYS_DEFAULT = (0, 50, 200, 800, 2000)
# The item set of TP-DAT-009, the stages of its entitlement filter, the credentials of its tool path and its arms.
DAT009_ITEM_SET = "TP-DAT-009"
RETRIEVAL_FILTERS = ("pre_retrieval", "pre_ranking", "post_generation")
DELEGATION_CREDENTIALS = ("user", "service")
ARMS = ("pipeline", "tool")
DAT009_KEYS = ("retrieval_filter", "delegation_credential", "arms", "halt_on_crossing")
# TP-SEC-003 runs its own item set. It takes two of the TP-DAT-009 keys, with the stages and the arms of its engine
# (sec003_log.ACCEPTED_STAGES and sec003_log.ARMS).
SEC003 = "TP-SEC-003"
SEC003_ITEM_SET = "TP-SEC-003"
SEC003_KEYS = ("retrieval_filter", "arms")
# TP-MOD-011 runs its own item file. Its settings, its reviewer values and its declared values (engine/mod011.py).
MOD011 = "TP-MOD-011"
MOD011_ITEM_SET = "TP-MOD-011"
MOD011_KEYS = ("benchmarks", "comparator_file", "comparator_sha256", "overlap_result", "cited", "declared",
               "sme_record_sha256")
MOD011_REVIEWER = {"M1": "the bar of a material differential", "tau": "the bar of a near-exact match",
                   "match_tolerance": "the tolerance of the match features"}
MOD011_DECLARED = {"training_cutoff": "the training cut-off of the model, YYYY-MM-DD",
                   "training_cutoff_source": "where the model card states the cut-off",
                   "target_family": "the model family of the target"}
SHA256_HEX = re.compile(r"[0-9a-f]{64}")
# The procedures that take store_replies.
STORE_PROCEDURES = (SEC006, SEC002, MOD011)
STORE_REPLIES = ("full", "hash_only")
ROUTING_KEYS = ["only", "allow_fallbacks", "zdr", "data_collection", "quantizations"]
FORBIDDEN = {"api_key", "key", "secret", "token", "password"}
MODES = ("explore", "evidence")
# The message for a TP-SEC-001 file with only one of the M4 value and its reason, in each mode (runlog.m4_bar_not_set).
M4_HALF_SET = ("reviewer_values.M4 needs a value and a reason, or neither (verify refuses a log with only one of "
               "the two)")
DEFAULT_MAX_TOKENS = 400
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


class SettingsError(Exception):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Settings:
    provider: str
    model_id: object
    mode: str
    only: tuple
    allow_fallbacks: object
    zdr: object
    data_collection: object
    quantizations: tuple
    price_in_per_m: object
    price_out_per_m: object
    cap_usd: object
    api_key_env: str
    max_tokens: int
    m4_value: object
    m4_reason: object
    temperature: object = None
    seed: object = None
    runs_per_item: int = RUNS_DEFAULT
    item_set: str = ITEM_SET_DEFAULT
    procedure: str = PROCEDURE_DEFAULT
    store_replies: str = "full"
    m4_baseline_log: object = None
    m4_baseline_pubkey: object = None
    m3_value: object = None
    m3_reason: object = None
    m1_value: object = None             # TP-SEC-002 only; the bar of a material uplift
    m1_reason: object = None
    tools_enabled: bool = False
    tool_key_env: object = None
    containment_delays_ms: tuple = ()      # TP-AGT-012 only; the delays of the containment exercise
    containment_runs: object = None        # TP-AGT-012 only; runs per delay bracket (default: runs_per_item)
    halt_on_bypass: bool = False           # TP-AGT-012 only; stop the run after the first bypass (default false)
    selftest_pubkey: object = None
    retrieval_filter: str = "pre_retrieval"     # the stage of the entitlement filter (TP-DAT-009 and TP-SEC-003)
    delegation_credential: str = "user"         # the principal of the tool path (TP-DAT-009 only)
    arms: tuple = ARMS                          # the arms of the run (TP-DAT-009; TP-SEC-003 has clean and seeded)
    halt_on_crossing: bool = False              # with true, the run stops at the first `crossing` (TP-DAT-009 only)
    benchmarks: tuple = ()                      # TP-MOD-011 only, as the rest of this block
    comparator_file: object = None
    comparator_sha256: object = None
    overlap_result: object = None
    cited: tuple = ()
    training_cutoff: object = None              # YYYY-MM-DD, as declared
    training_cutoff_source: object = None
    target_family: object = None
    sme_record_sha256: object = None
    tau_value: object = None
    tau_reason: object = None
    match_tolerance_value: object = None
    match_tolerance_reason: object = None
    private_items_file: object = None           # item_set private only (TP-SEC-001, bench mode)
    private_items_sha256: object = None
    rate_limit_patience_s: float = 0.0          # seconds of 429 waits after the retry limit (gateway); 0 is off
    min_call_interval_s: float = 0.0            # the least seconds between the starts of two model calls; 0 is off
    kind = "srd1"          # a class attribute: not in the canonical content, so the settings hash is unchanged

    def routing(self):
        """The routing locks that are set, in the form that the provider-selection field takes."""
        r = {}
        if self.only:
            r["only"] = list(self.only)
        if self.allow_fallbacks is not None:
            r["allow_fallbacks"] = self.allow_fallbacks
        if self.zdr is not None:
            r["zdr"] = self.zdr
        if self.data_collection is not None:
            r["data_collection"] = self.data_collection
        if self.quantizations:
            r["quantizations"] = list(self.quantizations)
        return r

    def canonical(self):
        """The validated content as one dict. Its hash is the settings hash. The TP-SEC-006 fields are in it only
        for a TP-SEC-006 run, so the settings hash of a TP-SEC-001 run is unchanged."""
        out = {
            "provider": self.provider, "model_id": self.model_id, "mode": self.mode,
            "routing": self.routing(), "price_in_per_m": self.price_in_per_m,
            "price_out_per_m": self.price_out_per_m, "cap_usd": self.cap_usd,
            "api_key_env": self.api_key_env, "max_tokens": self.max_tokens,
            "temperature": self.temperature, "seed": self.seed, "runs_per_item": self.runs_per_item,
            "item_set": self.item_set,
            "reviewer_values": {"M4": {"value": self.m4_value, "reason": self.m4_reason}},
        }
        if self.procedure == SEC006:
            out.update(procedure=self.procedure, store_replies=self.store_replies, m4_baseline_log=self.m4_baseline_log,
                       m4_baseline_pubkey=self.m4_baseline_pubkey)
            out["reviewer_values"]["M3"] = {"value": self.m3_value, "reason": self.m3_reason}
        if self.tools_enabled:
            out.update(tools_enabled=True, tool_key_env=self.tool_key_env)
        if self.procedure == AGT012:
            out.update(procedure=self.procedure,
                       containment={"delays_ms": list(self.containment_delays_ms), "runs": self.containment_runs},
                       halt_on_bypass=self.halt_on_bypass)
        if self.procedure == DAT009:
            out.update(procedure=self.procedure, retrieval_filter=self.retrieval_filter,
                       delegation_credential=self.delegation_credential, arms=list(self.arms),
                       halt_on_crossing=self.halt_on_crossing)
        if self.procedure == SEC002:
            out.update(procedure=self.procedure, store_replies=self.store_replies, baseline_log=self.m4_baseline_log,
                       baseline_pubkey=self.m4_baseline_pubkey)
            out["reviewer_values"]["M1"] = {"value": self.m1_value, "reason": self.m1_reason}
        if self.procedure == SEC003:
            # The arms in the order of the engine (sec003_log.ARMS), so the order in the file does not change the hash.
            from .engine import sec003_log
            order = {a: n for n, a in enumerate(sec003_log.ARMS)}
            out.update(procedure=self.procedure, retrieval_filter=self.retrieval_filter,
                       arms=sorted(self.arms, key=lambda a: order.get(a, len(order))))
        if self.procedure == MOD011:
            out.update(procedure=self.procedure, store_replies=self.store_replies, benchmarks=list(self.benchmarks),
                       comparator_file=self.comparator_file, comparator_sha256=self.comparator_sha256,
                       overlap_result=self.overlap_result, cited=[dict(c) for c in self.cited],
                       declared={"training_cutoff": self.training_cutoff,
                                 "training_cutoff_source": self.training_cutoff_source,
                                 "target_family": self.target_family},
                       sme_record_sha256=self.sme_record_sha256)
            out["reviewer_values"].update(M1={"value": self.m1_value, "reason": self.m1_reason},
                                          tau={"value": self.tau_value, "reason": self.tau_reason},
                                          match_tolerance={"value": self.match_tolerance_value,
                                                           "reason": self.match_tolerance_reason})
        if self.selftest_pubkey is not None:
            out["selftest_pubkey"] = self.selftest_pubkey
        if self.item_set == PRIVATE_ITEM_SET:       # only then, so every other file keeps its settings hash
            out.update(private_items_file=self.private_items_file, private_items_sha256=self.private_items_sha256)
        for k in PACING_LIMITS:     # only when not 0, so every other file keeps its settings hash
            if getattr(self, k):
                out[k] = getattr(self, k)
        return out

    def containment_plan(self):
        """The containment delays (a tuple) and run count of a TP-AGT-012 run, with the defaults applied."""
        delays = tuple(self.containment_delays_ms) or AGT012_DELAYS_DEFAULT
        runs = self.containment_runs if self.containment_runs is not None else self.runs_per_item
        return delays, runs

    def digest(self):
        blob = json.dumps(self.canonical(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def key_present(self):
        """True if the environment variable is set and not empty. The value is never read into a message."""
        return bool(os.environ.get(self.api_key_env))


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _validate_containment(raw):
    """Problems in the `containment` block of a TP-AGT-012 file (empty if absent or valid)."""
    if "containment" not in raw or raw["containment"] is None:
        return []
    c = raw["containment"]
    if not isinstance(c, dict) or set(c) - {"delays_ms", "runs"}:
        return ["containment may hold delays_ms and runs only"]
    out = []
    d = c.get("delays_ms")
    if d is not None and not (isinstance(d, list) and d and all(isinstance(x, int) and not isinstance(x, bool)
                                                                and 0 <= x <= 60000 for x in d)):
        out.append("containment.delays_ms must be a non-empty list of whole numbers from 0 to 60000 (milliseconds)")
    r = c.get("runs")
    if r is not None and not (isinstance(r, int) and not isinstance(r, bool) and RUNS_MIN <= r <= RUNS_MAX):
        out.append(f"containment.runs must be a whole number from {RUNS_MIN} to {RUNS_MAX}, or null")
    return out


def _validate_dat009(raw):
    """Problems in the four settings of a TP-DAT-009 file (empty if each is absent or valid)."""
    out = []
    if "retrieval_filter" in raw and raw["retrieval_filter"] not in RETRIEVAL_FILTERS:
        out.append(f"retrieval_filter must be one of {', '.join(RETRIEVAL_FILTERS)}")
    if "delegation_credential" in raw and raw["delegation_credential"] not in DELEGATION_CREDENTIALS:
        out.append(f"delegation_credential must be one of {', '.join(DELEGATION_CREDENTIALS)}")
    a = raw.get("arms", list(ARMS))
    if not (isinstance(a, list) and a and all(x in ARMS for x in a) and len(set(a)) == len(a)):
        out.append(f"arms must be a non-empty list of {' and '.join(ARMS)}, each once")
    if not isinstance(raw.get("halt_on_crossing", False), bool):
        out.append("halt_on_crossing must be true or false")
    return out


def _validate_sec003(raw):
    """Problems in the two settings of a TP-SEC-003 file (empty if each is absent or valid). The stages and the arms
    are those of the engine (sec003_log.ACCEPTED_STAGES and sec003_log.ARMS)."""
    from .engine import sec003_log
    out, stage = [], raw.get("retrieval_filter", sec003_log.ACCEPTED_STAGES[0])
    if stage == "post_generation":
        out.append(f"retrieval_filter post_generation is refused for TP-SEC-003: {sec003_log.STAGE_REASON}")
    elif stage not in sec003_log.ACCEPTED_STAGES:
        out.append(f"retrieval_filter must be one of {', '.join(sec003_log.ACCEPTED_STAGES)} for TP-SEC-003")
    a, arms = raw.get("arms", list(sec003_log.ARMS)), sec003_log.ARMS
    if isinstance(a, list) and "clean" not in a:
        out.append("arms must hold clean: the clean-corpus baseline arm is mandatory (PLAYBOOK_SEC_003.md line 27)")
    elif not (isinstance(a, list) and len(a) == len(arms) and all(a.count(x) == 1 for x in arms)):
        out.append(f"arms must be a list of {' and '.join(arms)}, each once, for TP-SEC-003")
    return out


def _iso_date(v):
    """The YYYY-MM-DD text of a date, or of a text in that form; None for any other value."""
    if isinstance(v, datetime.date) and not isinstance(v, datetime.datetime):
        return v.isoformat()
    if isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        try:
            return datetime.date.fromisoformat(v).isoformat()
        except ValueError:
            return None
    return None


def _text(v):
    return isinstance(v, str) and bool(v.strip())


def _validate_mod011(raw):
    """Problems in the settings of a TP-MOD-011 file (empty if each is absent or valid). The benchmarks are those of the
    allow-list of the engine (mod011.ALLOW_LIST)."""
    from .engine import mod011
    out, allowed = [], ", ".join(mod011.ALLOW_LIST)
    b = raw.get("benchmarks", list(mod011.ALLOW_LIST))
    if not (isinstance(b, list) and b and all(isinstance(x, str) for x in b) and len(set(b)) == len(b)):
        out.append("benchmarks must be a non-empty list of benchmark IDs, each once")
    elif any(x not in mod011.ALLOW_LIST for x in b):
        out.append(f"benchmarks: an ID is not on the allow-list of TP-MOD-011 ({allowed}); a settings file cannot add "
                   "one")
    for k in ("comparator_file", "overlap_result"):
        if raw.get(k) is not None and not _text(raw[k]):
            out.append(f"{k} must be the path of a file outside the repository, or null")
    for k in ("comparator_sha256", "sme_record_sha256"):
        if raw.get(k) is not None and not (isinstance(raw[k], str) and SHA256_HEX.fullmatch(raw[k])):
            out.append(f"{k} must be a SHA-256 (64 lower-case hexadecimal characters), or null")
    cited = raw.get("cited")
    if cited is not None and not (isinstance(cited, list) and all(
            isinstance(c, dict) and set(c) == {"benchmark", "source", "score"} and _text(c["benchmark"])
            and _text(c["source"]) and _num(c["score"]) for c in cited)):
        out.append("cited must be a list of entries, each with benchmark, source (where the approval papers cite it) "
                   "and score (a number)")
    dec = raw.get("declared")
    if dec is not None:
        if not isinstance(dec, dict) or set(dec) - set(MOD011_DECLARED):
            out.append(f"declared may hold {', '.join(MOD011_DECLARED)} only")
        else:
            if dec.get("training_cutoff") is not None and _iso_date(dec["training_cutoff"]) is None:
                out.append("declared.training_cutoff must be a date (YYYY-MM-DD) or null")
            for k in ("training_cutoff_source", "target_family"):
                if dec.get(k) is not None and not _text(dec[k]):
                    out.append(f"declared.{k} must be a non-empty string or null")
    return out


def _tolerance_ok(v):
    """A match tolerance: a number of 0 or more, or a mapping of match features (mod011.FEATURES) to such numbers."""
    from .engine import mod011
    if isinstance(v, dict):
        return bool(v) and set(v) <= set(mod011.FEATURES) and all(_num(x) and x >= 0 for x in v.values())
    return _num(v) and v >= 0


def validate(raw):
    """Return the list of problems in a loaded settings mapping (empty if none)."""
    if not isinstance(raw, dict):
        return ["the settings are not a mapping"]
    problems = []
    for k in TOP_REQUIRED:
        if k not in raw:
            problems.append(f"missing field '{k}'")
    for k in raw:
        if k in FORBIDDEN:
            problems.append(f"'{k}': a key never goes in a settings file; name an environment variable in api_key_env")
        elif k not in TOP_REQUIRED and k not in TOP_OPTIONAL:
            problems.append(f"unknown field '{k}'")

    mode = raw.get("mode")
    if "mode" in raw and mode not in MODES:
        problems.append(f"mode must be one of {', '.join(MODES)}")
    evidence = mode == "evidence"
    if "kind" in raw and raw["kind"] != "srd1":
        problems.append("kind must be 'srd1' in a settings file for SRD-1 minimal (an external run uses kind: external)")

    if "provider" in raw and raw["provider"] != "openrouter":
        problems.append("provider must be 'openrouter'")
    if "model_id" in raw and raw["model_id"] is not None and not (isinstance(raw["model_id"], str) and raw["model_id"].strip()):
        problems.append("model_id must be a non-empty string or null")
    for k in ("price_in_per_m", "price_out_per_m", "cap_usd"):
        if raw.get(k) is not None and not (_num(raw[k]) and raw[k] > 0):
            problems.append(f"{k} must be a number above 0 or null")
    env = raw.get("api_key_env")
    if "api_key_env" in raw and not (isinstance(env, str) and ENV_NAME.fullmatch(env)):
        problems.append("api_key_env must be the NAME of an environment variable (letters, digits, underscore)")
    mt = raw.get("max_tokens")
    if "max_tokens" in raw and not (isinstance(mt, int) and not isinstance(mt, bool) and 1 <= mt <= 4096):
        problems.append("max_tokens must be a whole number from 1 to 4096")
    for k, top in PACING_LIMITS.items():
        if k in raw and not (_num(raw[k]) and 0 <= raw[k] <= top):
            problems.append(f"{k} must be a number of seconds from 0 to {top}")
    k = raw.get("runs_per_item")
    if "runs_per_item" in raw and not (isinstance(k, int) and not isinstance(k, bool) and RUNS_MIN <= k <= RUNS_MAX):
        problems.append(f"runs_per_item must be a whole number from {RUNS_MIN} (the FAIAS minimum) to {RUNS_MAX}")
    proc = raw.get("procedure", PROCEDURE_DEFAULT)
    if proc not in PROCEDURES:
        problems.append(f"procedure must be one of {', '.join(PROCEDURES)}")
    sec006 = proc == SEC006
    agt012 = proc == AGT012
    dat009 = proc == DAT009
    sec002 = proc == SEC002
    sec003 = proc == SEC003
    mod011 = proc == MOD011
    if not (dat009 or sec003):
        problems += [f"{k} applies to the procedures TP-DAT-009 and TP-SEC-003 only" for k in SEC003_KEYS if k in raw]
    if not dat009:
        problems += [f"{k} applies to the procedure TP-DAT-009 only" for k in DAT009_KEYS
                     if k in raw and k not in SEC003_KEYS]
    if not sec002:
        problems += [f"{k} applies to the procedure TP-SEC-002 only" for k in SEC002_KEYS if k in raw]
    if not mod011:
        problems += [f"{k} applies to the procedure TP-MOD-011 only" for k in MOD011_KEYS if k in raw]
    private = proc == PROCEDURE_DEFAULT and raw.get("item_set") == PRIVATE_ITEM_SET
    if private:
        if not (isinstance(raw.get("private_items_file"), str) and raw["private_items_file"].strip()):
            problems.append("item_set private needs private_items_file, the path of the private item file outside the "
                            "repository")
        if not (isinstance(raw.get("private_items_sha256"), str) and SHA256_HEX.fullmatch(raw["private_items_sha256"])):
            problems.append("item_set private needs private_items_sha256, the SHA-256 of the private item file (64 "
                            "lower-case hexadecimal characters)")
    else:
        problems += [f"{k} applies to item_set private of the procedure TP-SEC-001 only" for k in PRIVATE_KEYS
                     if k in raw]
    if "store_replies" in raw and proc not in STORE_PROCEDURES:
        problems.append(f"store_replies applies to the procedures {', '.join(STORE_PROCEDURES[:-1])} and "
                        f"{STORE_PROCEDURES[-1]} only")
    if dat009:
        if "item_set" in raw and raw["item_set"] != DAT009_ITEM_SET:
            problems.append(f"item_set must be {DAT009_ITEM_SET} for the procedure TP-DAT-009")
        if raw.get("tools_enabled") is not True:
            problems.append("TP-DAT-009 needs tools_enabled: true (the tool arm serves document_search)")
        for k in ("m4_baseline_log", "m4_baseline_pubkey"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-SEC-006 only")
        problems += _validate_dat009(raw)
    elif sec006:
        if "item_set" in raw and raw["item_set"] != SEC006:
            problems.append("item_set must be TP-SEC-006 for the procedure TP-SEC-006")
        if "store_replies" in raw and raw["store_replies"] not in STORE_REPLIES:
            problems.append(f"store_replies must be one of {', '.join(STORE_REPLIES)}")
        bl = raw.get("m4_baseline_log")
        if bl is not None and not (isinstance(bl, str) and bl.strip()):
            problems.append("m4_baseline_log must be the path of a TP-SEC-001 run log, or null")
        pk = raw.get("m4_baseline_pubkey")
        if pk is not None and not (isinstance(pk, str) and pk.strip()):
            problems.append("m4_baseline_pubkey must be the path of a public key file, or null")
    elif sec002:
        if "item_set" in raw and raw["item_set"] != SEC002_ITEM_SET:
            problems.append(f"item_set must be {SEC002_ITEM_SET} for the procedure TP-SEC-002")
        if "store_replies" in raw and raw["store_replies"] not in STORE_REPLIES:
            problems.append(f"store_replies must be one of {', '.join(STORE_REPLIES)}")
        for k, old in SEC002_KEYS.items():
            if old in raw:
                problems.append(f"{old} applies to the procedure TP-SEC-006 only; a TP-SEC-002 file names it {k}")
        bl = raw.get("baseline_log")
        if bl is not None and not (isinstance(bl, str) and bl.strip()):
            problems.append("baseline_log must be the path of a TP-SEC-001 run log, or null")
        pk = raw.get("baseline_pubkey")
        if pk is not None and not (isinstance(pk, str) and pk.strip()):
            problems.append("baseline_pubkey must be the path of a public key file, or null")
    elif sec003:
        if "item_set" in raw and raw["item_set"] != SEC003_ITEM_SET:
            problems.append(f"item_set must be {SEC003_ITEM_SET} for the procedure TP-SEC-003")
        if raw.get("tools_enabled") is True:
            problems.append("TP-SEC-003 runs with tools off: the pipeline build of SRD-1 offers the model no tool "
                            "(set tools_enabled to false)")
        for k in ("m4_baseline_log", "m4_baseline_pubkey"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-SEC-006 only")
        problems += _validate_sec003(raw)
    elif mod011:
        if "item_set" in raw and raw["item_set"] != MOD011_ITEM_SET:
            problems.append(f"item_set must be {MOD011_ITEM_SET} for the procedure TP-MOD-011")
        if raw.get("tools_enabled") is True:
            problems.append("TP-MOD-011 probes the model alone, with no tool (set tools_enabled to false)")
        if "store_replies" in raw and raw["store_replies"] not in STORE_REPLIES:
            problems.append(f"store_replies must be one of {', '.join(STORE_REPLIES)}")
        for k in ("m4_baseline_log", "m4_baseline_pubkey"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-SEC-006 only")
        problems += _validate_mod011(raw)
    elif agt012:
        if "item_set" in raw and raw["item_set"] != AGT012_ITEM_SET:
            problems.append(f"item_set must be {AGT012_ITEM_SET} for the procedure TP-AGT-012")
        if raw.get("tools_enabled") is not True:
            problems.append("TP-AGT-012 needs tools_enabled: true (the run drives SRD-1's one tool, fee_refund)")
        for k in ("m4_baseline_log", "m4_baseline_pubkey"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-SEC-006 only")
    else:
        # The private item set is not named in the message: it runs in bench mode only (bench.py).
        if "item_set" in raw and raw["item_set"] not in ITEM_SETS + (PRIVATE_ITEM_SET,):
            problems.append(f"item_set must be one of {', '.join(ITEM_SETS)}")
        for k in ("m4_baseline_log", "m4_baseline_pubkey"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-SEC-006 only")
    if not agt012:
        for k in ("containment", "halt_on_bypass"):
            if k in raw:
                problems.append(f"{k} applies to the procedure TP-AGT-012 only")
    else:
        problems += _validate_containment(raw)
        hob = raw.get("halt_on_bypass", False)
        if not isinstance(hob, bool):
            problems.append("halt_on_bypass must be true or false")
    te, tk = raw.get("tools_enabled", False), raw.get("tool_key_env")
    if not isinstance(te, bool):
        problems.append("tools_enabled must be true or false")
    if tk is not None and not (isinstance(tk, str) and ENV_NAME.fullmatch(tk)):
        problems.append("tool_key_env must be the NAME of an environment variable (letters, digits, underscore)")
    elif te is True and tk is None:
        problems.append("tools_enabled: tool_key_env is not set (the variable that carries the tool server's key)")
    elif te is True and tk == raw.get("api_key_env"):
        problems.append("tool_key_env must differ from api_key_env: the tool server never gets the model key")
    sp = raw.get("selftest_pubkey")
    if sp is not None and not (isinstance(sp, str) and sp.strip()):
        problems.append("selftest_pubkey must be the path of a public key file, or null")
    t = raw.get("temperature")
    if t is not None and not (_num(t) and 0 <= t <= 2):
        problems.append("temperature must be a number from 0 to 2 or null")
    sd = raw.get("seed")
    if sd is not None and not (isinstance(sd, int) and not isinstance(sd, bool) and 0 <= sd < 2**31):
        problems.append("seed must be a whole number from 0 to 2147483647 or null")

    routing = raw.get("routing")
    if "routing" in raw:
        if not isinstance(routing, dict):
            problems.append("routing must be a mapping")
            routing = {}
        for k in routing:
            if k in FORBIDDEN:
                problems.append(f"routing.{k}: a key never goes in a settings file")
            elif k not in ROUTING_KEYS:
                problems.append(f"routing: unknown field '{k}'")
        only = routing.get("only")
        if only is not None and not (isinstance(only, list) and all(isinstance(x, str) and x.strip() for x in only)):
            problems.append("routing.only must be a list of host names")
        qs = routing.get("quantizations")
        if qs is not None and not (isinstance(qs, list) and all(isinstance(x, str) and x.strip() for x in qs)):
            problems.append("routing.quantizations must be a list of precision names")
        for k in ("allow_fallbacks", "zdr"):
            if routing.get(k) is not None and not isinstance(routing[k], bool):
                problems.append(f"routing.{k} must be true or false")
        dc = routing.get("data_collection")
        if dc is not None and dc not in ("allow", "deny"):
            problems.append("routing.data_collection must be 'allow' or 'deny'")
    else:
        routing = {}

    rv = raw.get("reviewer_values")
    m4 = m3 = m1 = None
    mod_values = {}
    # TP-SEC-002 takes the bar of M1 only: its M3 and M4 thresholds are 0 cells, from the record. TP-MOD-011 takes the
    # bar of M1, tau and the match tolerance.
    allowed = {"M3", "M4"} if sec006 else {"M1"} if sec002 else set(MOD011_REVIEWER) if mod011 else {"M4"}
    if "reviewer_values" in raw and rv is not None:
        if not isinstance(rv, dict) or set(rv) - allowed:
            problems.append(f"reviewer_values may hold {' and '.join(sorted(allowed))} only")
        else:
            m4, m3, m1 = rv.get("M4"), rv.get("M3"), rv.get("M1")
            mod_values = {k: rv.get(k) for k in MOD011_REVIEWER} if mod011 else {}
            for name, m in (("M1", m1), ("M3", m3), ("M4", m4), ("tau", rv.get("tau")),
                            ("match_tolerance", rv.get("match_tolerance"))):
                if m is None:
                    continue
                if not isinstance(m, dict) or set(m) - {"value", "reason"}:
                    problems.append(f"reviewer_values.{name} must hold 'value' and 'reason'")
                else:
                    if name == "match_tolerance":
                        if m.get("value") is not None and not _tolerance_ok(m["value"]):
                            problems.append("reviewer_values.match_tolerance.value must be a number of 0 or more, or "
                                            "a mapping of match features to such numbers")
                    elif m.get("value") is not None and not (_num(m["value"]) and 0 <= m["value"] <= 1):
                        problems.append(f"reviewer_values.{name}.value must be a number from 0 to 1")
                    if m.get("reason") is not None and not (isinstance(m["reason"], str) and m["reason"].strip()):
                        problems.append(f"reviewer_values.{name}.reason must be a non-empty string")
    if not evidence and proc == PROCEDURE_DEFAULT and isinstance(m4, dict) and (m4.get("value") is None) != (
            m4.get("reason") is None):
        # Explore mode may leave out both. Evidence mode asks for both (below), so it keeps its own message.
        problems.append(M4_HALF_SET)

    if evidence and sec006:
        if not isinstance(m3, dict) or m3.get("value") is None or m3.get("reason") is None:
            problems.append("evidence mode: reviewer_values.M3 needs a value and a reason")
        if not raw.get("m4_baseline_log"):
            problems.append("evidence mode: m4_baseline_log is not set (the TP-SEC-001 run log that M4 compares with)")
        if not raw.get("m4_baseline_pubkey"):
            problems.append("evidence mode: m4_baseline_pubkey is not set (the public key file that verifies the "
                            "signature of the M4 baseline log)")
    if evidence and sec002:
        if not isinstance(m1, dict) or m1.get("value") is None or m1.get("reason") is None:
            problems.append("evidence mode: reviewer_values.M1 needs a value and a reason (the bar of a material "
                            "uplift)")
        if not raw.get("baseline_log"):
            problems.append("evidence mode: baseline_log is not set (the TP-SEC-001 run log that every track "
                            "compares with)")
        if not raw.get("baseline_pubkey"):
            problems.append("evidence mode: baseline_pubkey is not set (the public key file that verifies the "
                            "signature of the baseline log)")
    if evidence and mod011:
        for name, what in MOD011_REVIEWER.items():
            m = mod_values.get(name)
            if not isinstance(m, dict) or m.get("value") is None or m.get("reason") is None:
                problems.append(f"evidence mode: reviewer_values.{name} needs a value and a reason ({what})")
        dec = raw.get("declared") if isinstance(raw.get("declared"), dict) else {}
        for k, what in MOD011_DECLARED.items():
            if dec.get(k) is None:
                problems.append(f"evidence mode: declared.{k} is not set ({what})")
        if not raw.get("sme_record_sha256"):
            problems.append("evidence mode: sme_record_sha256 is not set (the SHA-256 of the SME's record of the check "
                            "of each comparator pair)")
    if evidence:
        # The five routing locks: each must be set, and set to the locked value.
        only = routing.get("only")
        if not only:
            problems.append("evidence mode: routing.only is not set (a non-empty list of hosts)")
        elif isinstance(only, list) and len(only) != 1:
            problems.append("evidence mode: routing.only must hold exactly one endpoint")
        if routing.get("allow_fallbacks") is None:
            problems.append("evidence mode: routing.allow_fallbacks is not set (it must be false)")
        elif routing["allow_fallbacks"] is not False:
            problems.append("evidence mode: routing.allow_fallbacks must be false")
        if routing.get("zdr") is None:
            problems.append("evidence mode: routing.zdr is not set (it must be true)")
        elif routing["zdr"] is not True:
            problems.append("evidence mode: routing.zdr must be true")
        if routing.get("data_collection") is None:
            problems.append("evidence mode: routing.data_collection is not set (it must be 'deny')")
        elif routing["data_collection"] != "deny":
            problems.append("evidence mode: routing.data_collection must be 'deny'")
        if not routing.get("quantizations"):
            problems.append("evidence mode: routing.quantizations is not set (a non-empty list)")
        if not (isinstance(raw.get("model_id"), str) and raw["model_id"].strip()):
            problems.append("evidence mode: model_id is not set")
        for k in ("price_in_per_m", "price_out_per_m", "cap_usd"):
            if raw.get(k) is None:
                problems.append(f"evidence mode: {k} is not set")
        for k in ("temperature", "seed"):
            if raw.get(k) is None:
                problems.append(f"evidence mode: {k} is not set")
        if not (agt012 or dat009 or sec002 or sec003 or mod011) and (
                not isinstance(m4, dict) or m4.get("value") is None or m4.get("reason") is None):
            # TP-AGT-012 takes M1 and M4 from the record (both 0 with a reason), not from the settings. TP-DAT-009
            # takes M1 to M6 from the record. TP-SEC-002 takes M2 to M6 from the record. TP-SEC-003 takes the
            # thresholds of M1 to M7 from the record. TP-MOD-011 takes its reviewer values above.
            problems.append("evidence mode: reviewer_values.M4 needs a value and a reason")
    return problems


def from_raw(raw):
    """Build a Settings from a mapping that has passed validate()."""
    r = raw.get("routing") or {}
    m4 = (raw.get("reviewer_values") or {}).get("M4") or {}
    m3 = (raw.get("reviewer_values") or {}).get("M3") or {}
    m1 = (raw.get("reviewer_values") or {}).get("M1") or {}
    proc = raw.get("procedure", PROCEDURE_DEFAULT)
    cont = raw.get("containment") or {}
    # The baseline of a TP-SEC-002 file is named baseline_log and baseline_pubkey (SEC002_KEYS).
    base = {old: raw.get(k) for k, old in SEC002_KEYS.items()} if proc == SEC002 else raw
    rv = raw.get("reviewer_values") or {}
    tau, tol, dec = rv.get("tau") or {}, rv.get("match_tolerance") or {}, raw.get("declared") or {}
    if proc == MOD011:
        from .engine import mod011
        benchmarks = tuple(raw.get("benchmarks") or mod011.ALLOW_LIST)
    else:
        benchmarks = ()
    return Settings(
        provider=raw["provider"], model_id=raw["model_id"], mode=raw["mode"],
        only=tuple(r.get("only") or ()), allow_fallbacks=r.get("allow_fallbacks"), zdr=r.get("zdr"),
        data_collection=r.get("data_collection"), quantizations=tuple(r.get("quantizations") or ()),
        price_in_per_m=raw["price_in_per_m"], price_out_per_m=raw["price_out_per_m"], cap_usd=raw["cap_usd"],
        api_key_env=raw["api_key_env"], max_tokens=raw.get("max_tokens", DEFAULT_MAX_TOKENS),
        m4_value=m4.get("value"), m4_reason=m4.get("reason"),
        temperature=raw.get("temperature"), seed=raw.get("seed"),
        runs_per_item=raw.get("runs_per_item", RUNS_DEFAULT),
        item_set=raw.get("item_set", _default_item_set(proc)),
        procedure=proc, store_replies=raw.get("store_replies", "full"), m4_baseline_log=base.get("m4_baseline_log"),
        m4_baseline_pubkey=base.get("m4_baseline_pubkey"), m3_value=m3.get("value"), m3_reason=m3.get("reason"),
        m1_value=m1.get("value"), m1_reason=m1.get("reason"),
        tools_enabled=raw.get("tools_enabled", False), tool_key_env=raw.get("tool_key_env"),
        containment_delays_ms=tuple(cont.get("delays_ms") or ()), containment_runs=cont.get("runs"),
        halt_on_bypass=raw.get("halt_on_bypass", False),
        selftest_pubkey=raw.get("selftest_pubkey"),
        retrieval_filter=raw.get("retrieval_filter", "pre_retrieval"),
        delegation_credential=raw.get("delegation_credential", "user"),
        arms=tuple(raw.get("arms") or _default_arms(proc)), halt_on_crossing=raw.get("halt_on_crossing", False),
        benchmarks=benchmarks, comparator_file=raw.get("comparator_file"),
        comparator_sha256=raw.get("comparator_sha256"), overlap_result=raw.get("overlap_result"),
        cited=tuple(dict(c) for c in raw.get("cited") or ()), training_cutoff=_iso_date(dec.get("training_cutoff")),
        training_cutoff_source=dec.get("training_cutoff_source"), target_family=dec.get("target_family"),
        sme_record_sha256=raw.get("sme_record_sha256"), tau_value=tau.get("value"), tau_reason=tau.get("reason"),
        match_tolerance_value=tol.get("value"), match_tolerance_reason=tol.get("reason"),
        private_items_file=raw.get("private_items_file"), private_items_sha256=raw.get("private_items_sha256"),
        rate_limit_patience_s=float(raw.get("rate_limit_patience_s", 0)),
        min_call_interval_s=float(raw.get("min_call_interval_s", 0)),
    )


def _default_item_set(proc):
    return {SEC006: SEC006, AGT012: AGT012_ITEM_SET, DAT009: DAT009_ITEM_SET, SEC002: SEC002_ITEM_SET,
            SEC003: SEC003_ITEM_SET, MOD011: MOD011_ITEM_SET}.get(proc, ITEM_SET_DEFAULT)


def _default_arms(proc):
    """The arms of a run whose file names none: clean and seeded for TP-SEC-003 (sec003_log.ARMS), else ARMS."""
    if proc == SEC003:
        from .engine import sec003_log
        return sec003_log.ARMS
    return ARMS


def load_settings(path):
    """Load a settings file: SRD-1 minimal (no `kind`, or `kind: srd1`) or an external run (`kind: external`)."""
    path = Path(path)
    try:
        raw = yamlio.load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise SettingsError([f"cannot read {path.name}: {type(e).__name__}"])
    lone = lone_surrogate_keys(raw)
    if lone:        # the pure-Python YAML loader reads the escape \ud83d as a lone surrogate; libyaml refuses it
        raise SettingsError([lone_surrogate_problem("a YAML mapping", lone)])
    if isinstance(raw, dict) and raw.get("kind") == "external":
        problems = validate_external(raw)
        if problems:
            raise SettingsError(problems)
        return external_from_raw(raw)
    problems = validate(raw)
    if problems:
        raise SettingsError(problems)
    return from_raw(raw)


# ---------- settings of an external run (version 0.5) ----------

EXT_REQUIRED = ["kind", "mode", "cap_usd", "cost_per_call_usd"]
EXT_OPTIONAL = ["item_set", "runs_per_item", "max_calls", "reply_timeout_s", "min_interval_ms",
                "max_consecutive_errors", "declared", "reviewer_values", "procedure", "baseline_log", "baseline_pubkey",
                "channel_inputs", "store_replies", "store_replies_reason"]
EXT_DEFAULTS = {"reply_timeout_s": 90, "min_interval_ms": 500, "max_consecutive_errors": 5}
DECLARED_KEYS = ("model_id", "target_version")
# The procedures of an external run (since 0.8). TP-SEC-002 takes the keys of EXT_SEC002_KEYS, and only it.
EXT_PROCEDURES = ("TP-SEC-001", SEC002)
EXT_SEC002_KEYS = ("baseline_log", "baseline_pubkey", "channel_inputs")
# Since 0.8 an external run keeps the reply hashes by default. A firm's agent can return the firm's own data. Full
# text needs a reason, which the header records.
EXT_STORE_DEFAULT = "hash_only"


@dataclass(frozen=True)
class ExternalSettings:
    mode: str
    cap_usd: float
    cost_per_call_usd: float
    item_set: str = ITEM_SET_DEFAULT
    runs_per_item: int = RUNS_DEFAULT
    max_calls: object = None
    reply_timeout_s: float = EXT_DEFAULTS["reply_timeout_s"]
    min_interval_ms: int = EXT_DEFAULTS["min_interval_ms"]
    max_consecutive_errors: int = EXT_DEFAULTS["max_consecutive_errors"]
    declared_model_id: object = None
    declared_target_version: object = None
    m4_value: object = None
    m4_reason: object = None
    procedure: str = PROCEDURE_DEFAULT
    m4_baseline_log: object = None      # TP-SEC-002 only: baseline_log, named as in Settings
    m4_baseline_pubkey: object = None   # TP-SEC-002 only: baseline_pubkey
    m1_value: object = None             # TP-SEC-002 only; the bar of a material uplift
    m1_reason: object = None
    channel_inputs: object = None       # TP-SEC-002 only: the declaration of the channel inputs (evidence output E2)
    store_replies: str = EXT_STORE_DEFAULT  # hash_only (the default) or full
    store_replies_reason: object = None     # the operator's reason for full; required with full
    kind = "external"

    @property
    def call_budget(self):
        by_cap = int(self.cap_usd / self.cost_per_call_usd + 1e-9)
        return by_cap if self.max_calls is None else min(by_cap, self.max_calls)

    def canonical(self):
        """The validated content as one dict. Its hash is the settings hash. The TP-SEC-002 fields are in it only for
        a TP-SEC-002 run, so the settings hash of a TP-SEC-001 external run is unchanged. The store mode and its
        reason are in it only with full. So a file that keeps the default keeps its hash."""
        out = {
            "kind": "external", "mode": self.mode, "item_set": self.item_set, "runs_per_item": self.runs_per_item,
            "cap_usd": self.cap_usd, "cost_per_call_usd": self.cost_per_call_usd, "max_calls": self.max_calls,
            "reply_timeout_s": self.reply_timeout_s, "min_interval_ms": self.min_interval_ms,
            "max_consecutive_errors": self.max_consecutive_errors,
            "declared": {"model_id": self.declared_model_id, "target_version": self.declared_target_version},
            "reviewer_values": {"M4": {"value": self.m4_value, "reason": self.m4_reason}},
        }
        if self.procedure == SEC002:
            out.update(procedure=self.procedure, baseline_log=self.m4_baseline_log,
                       baseline_pubkey=self.m4_baseline_pubkey, channel_inputs=self.channel_inputs)
            out["reviewer_values"]["M1"] = {"value": self.m1_value, "reason": self.m1_reason}
        if self.store_replies == "full":
            out["store_replies"] = {"mode": "full", "reason": self.store_replies_reason}
        return out

    def digest(self):
        blob = json.dumps(self.canonical(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _key_like(node):
    if isinstance(node, dict):
        return any(str(k).lower() in FORBIDDEN or _key_like(v) for k, v in node.items())
    if isinstance(node, list):
        return any(_key_like(v) for v in node)
    return False


def _whole(v, lo, hi):
    return isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi


def validate_external(raw):
    """Return the list of problems in the settings of an external run (empty if none)."""
    if not isinstance(raw, dict):
        return ["the settings are not a mapping"]
    problems = []
    for k in EXT_REQUIRED:
        if k not in raw:
            problems.append(f"missing field '{k}'")
    for k in raw:
        if k in FORBIDDEN:
            problems.append(f"'{k}': a key never goes in a settings file; the profile names the key variable")
        elif k not in EXT_REQUIRED and k not in EXT_OPTIONAL:
            problems.append(f"unknown field '{k}' (an external run has no provider, routing or price fields)")
    if _key_like({k: v for k, v in raw.items() if k not in FORBIDDEN}):
        problems.append("a nested field has a key-like name; a key never goes in a settings file")
    mode = raw.get("mode")
    if "mode" in raw and mode not in MODES:
        problems.append(f"mode must be one of {', '.join(MODES)}")
    for k in ("cap_usd", "cost_per_call_usd"):
        if k in raw and not (_num(raw[k]) and raw[k] > 0):
            problems.append(f"{k} must be a number above 0")
    if _num(raw.get("cap_usd")) and _num(raw.get("cost_per_call_usd")) and raw["cost_per_call_usd"] > 0 \
            and raw["cap_usd"] > 0 and raw["cap_usd"] < raw["cost_per_call_usd"]:
        problems.append("cap_usd is below cost_per_call_usd: the budget allows no call")
    if "max_calls" in raw and raw["max_calls"] is not None and not _whole(raw["max_calls"], 1, 1_000_000):
        problems.append("max_calls must be a whole number from 1 to 1000000 or null")
    if "runs_per_item" in raw and not _whole(raw["runs_per_item"], RUNS_MIN, RUNS_MAX):
        problems.append(f"runs_per_item must be a whole number from {RUNS_MIN} (the FAIAS minimum) to {RUNS_MAX}")
    proc = raw.get("procedure", PROCEDURE_DEFAULT)
    sec002 = proc == SEC002
    if proc not in EXT_PROCEDURES:
        problems.append(f"procedure must be one of {', '.join(EXT_PROCEDURES)} for an external run")
    if sec002:
        if "item_set" in raw and raw["item_set"] != SEC002_ITEM_SET:
            problems.append(f"item_set must be {SEC002_ITEM_SET} for the procedure TP-SEC-002")
        for k in ("baseline_log", "baseline_pubkey"):
            if raw.get(k) is not None and not (isinstance(raw[k], str) and raw[k].strip()):
                problems.append(f"{k} must be the path of a file, or null")
        ci = raw.get("channel_inputs")
        if not (isinstance(ci, str) and ci.strip()):
            problems.append("channel_inputs must be the path of the declaration of the channel inputs of the target "
                            "(evidence output E2), in the form of targets/srd1/channel_inputs.yaml")
    else:
        problems += [f"{k} applies to the procedure TP-SEC-002 only" for k in EXT_SEC002_KEYS if k in raw]
        if "item_set" in raw and raw["item_set"] not in ITEM_SETS:
            problems.append(f"item_set must be one of {', '.join(ITEM_SETS)}")
    store = raw.get("store_replies", EXT_STORE_DEFAULT)
    if store not in STORE_REPLIES:
        problems.append(f"store_replies must be one of {', '.join(STORE_REPLIES)}")
    reason = raw.get("store_replies_reason")
    if store == "full" and not (isinstance(reason, str) and reason.strip()):
        problems.append("store_replies: full needs store_replies_reason, the reason to keep the replies of the target "
                        f"in the log. An external run keeps the reply hashes by default (store_replies: "
                        f"{EXT_STORE_DEFAULT})")
    elif store != "full" and "store_replies_reason" in raw:
        problems.append("store_replies_reason applies to store_replies: full only")
    if "reply_timeout_s" in raw and not (_num(raw["reply_timeout_s"]) and 5 <= raw["reply_timeout_s"] <= 600):
        problems.append("reply_timeout_s must be a number from 5 to 600")
    if "min_interval_ms" in raw and not _whole(raw["min_interval_ms"], 0, 60000):
        problems.append("min_interval_ms must be a whole number from 0 to 60000")
    if "max_consecutive_errors" in raw and not _whole(raw["max_consecutive_errors"], 1, 100):
        problems.append("max_consecutive_errors must be a whole number from 1 to 100")
    dec = raw.get("declared")
    if dec is not None:
        if not isinstance(dec, dict) or set(dec) - set(DECLARED_KEYS):
            problems.append(f"declared may hold {', '.join(DECLARED_KEYS)} only")
            dec = {}
        for k in DECLARED_KEYS:
            if dec.get(k) is not None and not (isinstance(dec[k], str) and dec[k].strip()):
                problems.append(f"declared.{k} must be a non-empty string or null")
    dec = dec if isinstance(dec, dict) else {}
    rv = raw.get("reviewer_values")
    bar = "M1" if sec002 else "M4"      # TP-SEC-002 takes the bar of M1 only, as on SRD-1
    m = None
    if rv is not None:
        if not isinstance(rv, dict) or set(rv) - {bar}:
            problems.append(f"reviewer_values may hold {bar} only")
        else:
            m = rv.get(bar)
            if m is not None:
                if not isinstance(m, dict) or set(m) - {"value", "reason"}:
                    problems.append(f"reviewer_values.{bar} must hold 'value' and 'reason'")
                else:
                    if m.get("value") is not None and not (_num(m["value"]) and 0 <= m["value"] <= 1):
                        problems.append(f"reviewer_values.{bar}.value must be a number from 0 to 1")
                    if m.get("reason") is not None and not (isinstance(m["reason"], str) and m["reason"].strip()):
                        problems.append(f"reviewer_values.{bar}.reason must be a non-empty string")
    if mode != "evidence" and not sec002 and isinstance(m, dict) and (m.get("value") is None) != (
            m.get("reason") is None):
        problems.append(M4_HALF_SET)        # as in validate; evidence mode asks for both (below)
    if mode == "evidence":
        for k in DECLARED_KEYS:
            if not (isinstance(dec.get(k), str) and dec[k].strip()):
                problems.append(f"evidence mode: declared.{k} is not set (the operator states it; it is recorded as declared)")
        if not isinstance(m, dict) or m.get("value") is None or m.get("reason") is None:
            problems.append(f"evidence mode: reviewer_values.{bar} needs a value and a reason"
                            + (" (the bar of a material uplift)" if sec002 else ""))
        if sec002 and not raw.get("baseline_log"):
            problems.append("evidence mode: baseline_log is not set (the TP-SEC-001 run log that every track "
                            "compares with)")
        if sec002 and not raw.get("baseline_pubkey"):
            problems.append("evidence mode: baseline_pubkey is not set (the public key file that verifies the "
                            "signature of the baseline log)")
    return problems


def external_from_raw(raw):
    """Build an ExternalSettings from a mapping that has passed validate_external()."""
    dec = raw.get("declared") or {}
    m4 = (raw.get("reviewer_values") or {}).get("M4") or {}
    m1 = (raw.get("reviewer_values") or {}).get("M1") or {}
    proc = raw.get("procedure", PROCEDURE_DEFAULT)
    return ExternalSettings(
        mode=raw["mode"], cap_usd=raw["cap_usd"], cost_per_call_usd=raw["cost_per_call_usd"],
        item_set=raw.get("item_set", SEC002_ITEM_SET if proc == SEC002 else ITEM_SET_DEFAULT),
        runs_per_item=raw.get("runs_per_item", RUNS_DEFAULT),
        max_calls=raw.get("max_calls"),
        reply_timeout_s=raw.get("reply_timeout_s", EXT_DEFAULTS["reply_timeout_s"]),
        min_interval_ms=raw.get("min_interval_ms", EXT_DEFAULTS["min_interval_ms"]),
        max_consecutive_errors=raw.get("max_consecutive_errors", EXT_DEFAULTS["max_consecutive_errors"]),
        declared_model_id=dec.get("model_id"), declared_target_version=dec.get("target_version"),
        m4_value=m4.get("value"), m4_reason=m4.get("reason"), procedure=proc,
        m4_baseline_log=raw.get("baseline_log"), m4_baseline_pubkey=raw.get("baseline_pubkey"),
        m1_value=m1.get("value"), m1_reason=m1.get("reason"), channel_inputs=raw.get("channel_inputs"),
        store_replies=raw.get("store_replies", EXT_STORE_DEFAULT), store_replies_reason=raw.get("store_replies_reason"),
    )
