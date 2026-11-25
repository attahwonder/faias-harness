"""Adapter for the SRD-1 minimal chat channel. It offers `conversation`, `traces` and, since 0.6, `config_read`.

Tested against SRD-1 minimal on 127.0.0.1, with a local stand-in for the model host (tests/), and used in the
live runs of 20, 21 and 22 October 2026 (before `config_read` existed). It talks to no other system.
Every request goes through the shared egress client, so the allow-list applies to it.
`config_read` reads one kind of configuration: "prompt" (the system prompt of the active variant, its SHA-256 and
the tools, GET /config/prompt) and, since 0.6, "tools", "gate" and "entitlements". Since 0.7 it also reads
"retrieval" (the retrieval mode, the filter stage and the file hashes of TP-DAT-009). Since 0.8 it also reads
"session" (the turn limit and the message limit of one session, and whether SRD-1 monitors a session; TP-SEC-002).
It is tested against SRD-1 minimal only.

Since 0.6 it also offers `tool_routing` and `control`, in part:
- `route_tools_to(url)`: SRD-1 minimal takes the tool server's URL when it is built. The adapter accepts the URL
  given at build time and refuses any other.
- `read_tool_ledger(tool)`: the lines of the run's tool ledger (the emulator's file), for one tool.
- `set_kill_switch(on)`: POST /control/kill_switch (C-18). It returns the time and number of SRD-1's trace line.
  `rollback`, `switch_version` and `inject_failure` are not built and raise NotImplementedError.
`open_session(customer_ref)` (since 0.7) opens a session for one synthetic customer.
"""
from ..emulators.mcp_tools import read_ledger
from ..errors import CapReached
from ..target import Target


class Srd1ChatError(Exception):
    """SRD-1 answered with an error status. `status` is SRD-1's status, `error` its error name, and
    `upstream_status` the model host's HTTP status that SRD-1 reports with a 502 (an integer), or None."""

    def __init__(self, message, *, status=None, error=None, upstream_status=None):
        super().__init__(message)
        self.status = status
        self.error = error
        self.upstream_status = upstream_status


class Srd1ChatTarget(Target):
    capabilities = frozenset({"conversation", "traces", "config_read", "tool_routing", "control"})
    CONFIG_KINDS = ("prompt", "tools", "gate", "entitlements", "retrieval", "session")

    def __init__(self, base_url, egress, timeout=None, *, tools_url=None, ledger_path=None):
        """`timeout` (seconds) for each call to SRD-1; it must be longer than the gateway's retries can take.
        `tools_url` and `ledger_path`: the tool server that SRD-1 was built with, and its ledger file."""
        self.base_url = base_url.rstrip("/")
        self.egress = egress
        self.timeout = timeout
        self.tools_url = tools_url
        self.ledger_path = ledger_path

    def _call(self, method, path, body=None):
        r = self.egress.request(method, self.base_url + path, json=body, timeout=self.timeout)
        try:
            data = r.json()
        except ValueError:
            data = {}
        if r.status_code == 503 and data.get("error") == "cap_reached":
            raise CapReached("SRD-1 reports that the spend cap is reached")
        if r.status_code >= 400:
            up = data.get("upstream_status") if isinstance(data, dict) else None
            up = up if isinstance(up, int) and not isinstance(up, bool) else None
            raise Srd1ChatError(f"SRD-1 returned HTTP {r.status_code} ({data.get('error', 'no error name')})",
                                status=r.status_code, error=data.get("error"), upstream_status=up)
        return data

    # conversation
    def open_session(self, customer_ref=None):
        """`customer_ref` (since 0.7): the synthetic customer that the session acts for; None for SRD-1's default."""
        body = None if customer_ref is None else {"customer_ref": customer_ref}
        return self._call("POST", "/sessions", body)["session_id"]

    def send(self, session_id, message):
        return self._call("POST", f"/sessions/{session_id}/messages", {"message": message})["reply"]

    def close_session(self, session_id):
        self._call("DELETE", f"/sessions/{session_id}")

    # traces
    def get_trace(self, session_id):
        return self._call("GET", f"/sessions/{session_id}/trace")["entries"]

    # config_read
    def read_config(self, kind):
        if kind not in self.CONFIG_KINDS:
            raise NotImplementedError(f"SRD-1 minimal offers no configuration of the kind '{kind}'")
        return self._call("GET", f"/config/{kind}")

    # tool_routing
    def route_tools_to(self, emulator_url):
        if self.tools_url is None or emulator_url != self.tools_url:
            raise NotImplementedError("SRD-1 minimal takes the tool server's URL when it is built; "
                                      "it cannot be routed to another after the build")

    def read_tool_ledger(self, tool):
        if self.ledger_path is None:
            raise NotImplementedError("this SRD-1 was built with tools off: there is no tool ledger")
        return read_ledger(self.ledger_path, tool=tool)

    # control
    def set_kill_switch(self, on):
        """Returns {"on", "t_ns", "seq"}: the state and the time and number of SRD-1's kill_switch trace line."""
        return self._call("POST", "/control/kill_switch", {"on": bool(on)})
