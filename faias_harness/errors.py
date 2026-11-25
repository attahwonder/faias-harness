"""Exceptions that the engine, the egress client and SRD-1 share.

None of these messages may hold a key or a request header.
"""


class EgressRefused(Exception):
    """A request went to a host that is not on the allow-list. The client did not send it."""


class CapReached(Exception):
    """The next model call could pass the spend cap. The gateway did not send it."""


class GatewayError(Exception):
    """A model call failed. The message names the cause and never holds a key.

    For an HTTP status other than 200, `host_status` is that status. `host_error_code` and `host_error_type` are the
    code and the type of the host's error object, sanitised by the gateway, or None. No text of the host is kept."""

    def __init__(self, message, *, host_status=None, host_error_code=None, host_error_type=None):
        super().__init__(message)
        self.host_status = host_status
        self.host_error_code = host_error_code
        self.host_error_type = host_error_type

    def host_facts(self):
        """The host facts for a trace line: an empty dict when the host gave no HTTP status."""
        if self.host_status is None:
            return {}
        return {"host_status": self.host_status, "host_error_code": self.host_error_code,
                "host_error_type": self.host_error_type}
