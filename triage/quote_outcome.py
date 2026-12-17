"""Describe a terminal run of observed errors on the direct, single-attempt quote path.

Return observations are adjacent checkpoints, not proof that error objects
or causes were propagated unchanged. Forwarders require a different chain.
"""

from __future__ import annotations

from triage import quote_receiver

_UN = "Unimplemented"
_RECOVERY = (
    ("method_return", "dispatch_return", "server"),
    ("dispatch_return", "inner_client", "between"),
    ("inner_client", "caller", "client"),
)


def _terminal(view):
    if view["caller"] == "OK":
        return "none"
    # Walk backwards. Missing checkpoints break the chain even when both
    # sides have the same status. An unregistered receiver supplies no
    # measured return from a server interceptor.
    inner = view["inner_client"]
    if inner is None:
        return "unknown"
    if inner == "OK":
        return "after_inner_client"
    dispatch = view["dispatch_return"]
    if dispatch is None:
        return "unknown"
    if dispatch == "OK":
        return "dispatch_to_client"
    method = view["method_return"]
    if method == "OK":
        return "method_to_dispatch"
    if method == _UN:
        return "method_return"
    if view["handled"] == 0:
        return "without_method"
    return "unknown"


def inspect(view):
    """Return None when invalid, 'unknown' on a gap and 'none' on caller success."""
    note = quote_receiver.review(view)
    if note is None:
        return None
    recoveries = [name for left, right, name in _RECOVERY if (view[left], view[right]) == (_UN, "OK")]
    return {**note, "recoveries": recoveries, "terminal": _terminal(view)}


def propose(selected, pages):
    """Start at the caller and read up to the first defensible terminal boundary."""
    from triage import quote_inquiry

    if type(selected) is not quote_inquiry.Target or type(pages) is not dict:
        return None
    if pages:
        view = quote_inquiry.observations(selected, pages)
        if view is None or "all" in pages or _terminal(view) != "unknown":
            return None
    return next((page for page in ("client", "returns", "entry") if page not in pages), None)
