"""Audit an investigator's public tool transcript without a store or labels.

Only challenge carts with a successful order and a non-empty read-back are in scope.
Intervene at submission, never retroactively at the first query. Missing telemetry
and an operation known not to have been executed are different observations.
"""

from __future__ import annotations

READ = "cartservice.GetCart"
EMPTY = "cartservice.EmptyCart"
CHARGE = "paymentservice.Charge"
ADD = "cartservice.AddItem"


def _request(op, value, reason):
    return {"state": "evidence_required", "reason": reason, "query": {"op": op, "value": value}}


def _one(rows):
    return rows[0] if len(rows) == 1 else None


def audit(task, history, submitted):
    """Return at most one next query or a minimally scoped, cited submission."""

    def observed(op, value):
        for i, turn in enumerate(history, 1):
            if turn["request"] == {"op": op, "value": value} and "matches" in turn["reply"]:
                return i, turn["reply"]["matches"]
        return None, []

    session = task["session"]
    step, records = observed("session", session)
    if not step:
        return _request("session", session, "missing_session_timeline")
    before = _one([e for e in records if e["method"] == READ and e["scope"] == "checkout"])
    if not before or before.get("session") != session or not before.get("lines"):
        return {"state": "abstain", "reason": "ambiguous_checkout"}
    order_id = before["request"]
    order_step, order = observed("request", order_id)
    if not order_step:
        return _request("request", order_id, "missing_order_boundary")
    charge = _one([e for e in order if e["method"] == CHARGE and e["status"] == "OK"])
    if not charge or before not in order or charge["tick"] <= before["tick"]:
        return {"state": "abstain", "reason": "ambiguous_payment"}
    reads = [e for e in records if e["method"] == READ and e["tick"] > charge["tick"]]
    if not reads or not reads[-1].get("lines"):
        return {"state": "keep", "reason": "no_residual_cart"}
    steps = [step, order_step]
    support = [before, charge, reads[-1]]
    clears = [e for e in order if e["method"] == EMPTY]
    later = [e for e in records if e["method"] == ADD and e["tick"] > charge["tick"]]
    clear = _one(clears)
    if not clears:
        coverage_step, rows = observed("coverage", order_id)
        if not coverage_step:
            return _request("coverage", order_id, "missing_capture_scope")
        coverage = _one(rows)
        if (
            not coverage
            or coverage.get("method") != EMPTY
            or coverage.get("request") != order_id
            or coverage.get("capture") not in {"sampled", "complete"}
            or later
        ):
            return {"state": "abstain", "reason": "ambiguous_coverage"}
        steps.append(coverage_step)
        support.append(coverage)
        if coverage["capture"] == "sampled":
            service, mechanism, reason = None, "insufficient_evidence", "absence_under_sampling"
        else:
            service, mechanism, reason = "checkoutservice", "missing_call", "complete_capture_no_clear"
    elif not clear or not charge["tick"] < clear["tick"] < reads[0]["tick"]:
        return {"state": "abstain", "reason": "ambiguous_clear"}
    else:
        support.append(clear)
        if later:
            if (
                len(later) != 1
                or later[0]["status"] != "OK"
                or reads[0]["lines"]
                or not reads[0]["tick"] < later[0]["tick"] < reads[-1]["tick"]
                or clear.get("session") != session
                or clear["status"] != "OK"
            ):
                return {"state": "abstain", "reason": "concurrent_cart_activity"}
            support.extend([reads[0], later[0]])
            service, mechanism, reason = None, "readded", "successful_clear_then_new_item"
        elif clear.get("session") and clear["session"] != session and clear["status"] == "OK":
            service, mechanism, reason = "checkoutservice", "wrong_key", "request_session_mismatch"
        elif clear.get("session") != session:
            return {"state": "abstain", "reason": "unknown_owner"}
        elif clear["status"] != "OK":
            service, mechanism, reason = "cartservice", "failed_write", "clear_returned_error"
        else:
            service, mechanism, reason = "cartservice", "ack_without_effect", "success_with_residual"
    events = [e["id"] for e in support]
    proposed = {"op": "submit", "object": service, "mechanism": mechanism, "events": events}
    old_refs = submitted.get("events")
    if (
        set(proposed) == set(submitted)
        and service == submitted["object"]
        and mechanism == submitted["mechanism"]
        and isinstance(old_refs, list)
        and all(isinstance(x, str) for x in old_refs)
        and sorted(old_refs) == sorted(events)
    ):
        return {"state": "keep", "reason": "consistent"}
    return {
        "state": "proposed",
        "reason": reason,
        "support_steps": sorted(steps),
        "first_sufficient_step": max(steps),
        "proposal": proposed,
    }
