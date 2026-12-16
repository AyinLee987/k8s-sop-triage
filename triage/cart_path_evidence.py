"""Read-only, per-attempt cart evidence. Never infer an unobserved fact from the menu of faults."""

from __future__ import annotations

from itertools import combinations

# The order breaks ties when reviewing an arbitrary partial transcript.
KEYS = ("dialed", "method_status", "resolver_ack", "admitted", "addresses", "units", "handled")
BUDGET = 3


def _valid(op, value):
    if value is None:
        return True
    if op in ("addresses", "units"):
        return type(value) is int and value >= 0
    if op == "resolver_ack":
        return type(value) is str and value in ("none", "rejected", "accepted")
    if op == "method_status":
        return type(value) is str and value in ("none", "OK", "Unavailable")
    return type(value) is bool


def _prefix(history):
    if type(history) not in (list, tuple) or len(history) > BUDGET:
        raise ValueError("invalid per-attempt prefix")
    known = {}
    for step in history:
        if type(step) not in (list, tuple) or len(step) != 2:
            raise ValueError("invalid observation")
        op, value = step
        if type(op) is not str or op not in KEYS or op in known or not _valid(op, value):
            raise ValueError("unknown, repeated or malformed observation")
        known[op] = value
    return known


def _conflict(values):
    """Only implications of this isolated one-attempt instrument, not correlations in the old controls."""
    status = values.get("method_status")
    method = None if status is None else status != "none"
    handled = values.get("handled")
    if method is not None and handled is not None and method != handled:
        return True
    chain = (
        values.get("dialed"),
        values.get("admitted"),
        method if method is not None else handled,
        True if values.get("units") else None,
    )
    return any(a is False and b is True for a, b in combinations(chain, 2))


def _requirements():
    """All findings need three direct readings, even when only one old condition fits."""
    yield ("dialed", "resolver_ack", "addresses"), {"dialed": False, "resolver_ack": "rejected"}
    for code in ("OK", "Unavailable"):
        yield ("dialed", "method_status", "units"), {"dialed": True, "method_status": code}
    yield ("dialed", "method_status", "admitted"), {"dialed": True, "method_status": "none"}


def _describe(values):
    if not values["dialed"]:
        return "nonempty_update_rejected" if values["addresses"] else "empty_update_rejected"
    code = values["method_status"]
    if code == "none":
        return "admission_without_method" if values["admitted"] else "dial_without_admission"
    method = "method_ok" if code == "OK" else "method_error"
    return method + ("_with_units" if values["units"] else "_without_units")


def review(history):
    """Requires catalog OK and cart Unavailable on one isolated POST 500 with complete, matched probes.

    A missing observation spends a read. The literal status 'none' is distinct
    from a missing observation. No finding authorizes a second POST.
    """
    values = _prefix(history)
    result = {
        "status": "unknown",
        "next": None,
        "finding": None,
        "units_observed": values.get("units"),
        "calls_left": BUDGET - len(history),
    }
    if _conflict(values):
        return {**result, "status": "conflict", "units_observed": None}
    options = []
    for needed, matches in _requirements():
        if any(key not in needed or val is None for key, val in values.items()):
            continue
        if any(key in values and values[key] != val for key, val in matches.items()):
            continue
        missing = [key for key in needed if key not in values]
        if not missing:
            return {**result, "status": "observed", "finding": _describe(values)}
        options.append(missing)
    if not options:
        return result
    # Prefer a reading required by all surviving findings. Break equal ties consistently.
    op = max(KEYS, key=lambda key: sum(key in needed for needed in options))
    return {**result, "status": "continue", "next": op}
