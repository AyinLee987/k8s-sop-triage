"""Prefix-only decisions for the four-query shopping investigation protocol.

No file access or evaluator imports. Each query yields a different mandatory witness.
The earliest provably wasted query can be located without access to future replies.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Frontier:
    latest: dict | None
    paid: dict | None
    read: dict | None
    clear: dict | None
    required: dict[str, str]


def _single(seq):
    data = list(seq)
    if len(data) != 1:
        raise ValueError("ambiguous transaction boundary")
    return data[0]


def _requested(rows, op, value):
    for row in rows:
        if row["request"] == {"op": op, "value": value}:
            return row["reply"].get("matches", [])
    return None


def frontier(task, rows):
    session, stop = task["session"], task["as_of"]
    required = {"ledger": session, "activity": session}
    ledger = _requested(rows, "ledger", session)
    latest = paid = read = clear = None
    if ledger is not None:
        visible = [x for x in ledger if x["tick"] <= stop]
        latest = max(visible, key=lambda x: x["tick"])
        paid = max((x for x in visible if x["status"] == "OK"), key=lambda x: x["tick"])
        required["trace"] = paid["request"]
        trace = _requested(rows, "trace", paid["request"])
        if trace is not None:
            read = _single(e for e in trace if e["method"] == "cartservice.GetCart")
            if read.get("session") != session or read["tick"] >= paid["tick"]:
                raise ValueError("checkout read does not precede payment")
            clears = [e for e in trace if e["method"] == "cartservice.EmptyCart" and e["tick"] <= stop]
            if clears:
                clear = _single(clears)
                if clear["tick"] <= paid["tick"]:
                    raise ValueError("unexpected cleanup order")
                required["key" if clear["status"] == "OK" else "retries"] = clear["id"]
            else:
                required["capture"] = paid["request"]
    return Frontier(latest, paid, read, clear, required)


def locate(task, rows):
    """Report the first decision incompatible with the required public witnesses.

    A query made before its prerequisite is visible is ambiguous. Refuse to blame
    an earlier valid action just because the usual ordering would be different.
    """
    seen = set()
    for index, row in enumerate(rows):
        f = frontier(task, rows[:index])
        req = row["request"]
        if not isinstance(req, dict):
            return {"step": index + 1, "issue": "invalid_query"}
        op = req.get("op")
        if op == "submit":
            missing = [k for k in f.required if k not in seen]
            if missing:
                return {"step": index + 1, "issue": "premature_submit"}
            if req.get("paid") != f.paid["request"]:
                return {"step": index + 1, "issue": "wrong_paid_reference"}
            if req.get("latest") != f.latest["request"]:
                return {"step": index + 1, "issue": "wrong_latest_reference"}
            return {"step": index + 1, "issue": "check_submission"}
        if not isinstance(op, str) or op not in task["tools"]:
            return {"step": index + 1, "issue": "invalid_query"}
        if op in seen:
            return {"step": index + 1, "issue": "duplicate_query"}
        if op not in f.required:
            if f.read is None:
                return {"step": index + 1, "issue": "unresolved_prerequisite"}
            return {"step": index + 1, "issue": "wrong_evidence_channel"}
        if f.required[op] != req.get("value"):
            return {"step": index + 1, "issue": "wrong_order" if op == "trace" else "wrong_scope"}
        if not row["reply"].get("matches"):
            return {"step": index + 1, "issue": "unavailable_result"}
        seen.add(op)
    raise ValueError("no final decision")


def next_query(task, history):
    f = frontier(task, history)
    for op, value in f.required.items():
        if _requested(history, op, value) is None:
            return {"op": op, "value": value}
    return None


def conclude(task, history):
    """Infer a bounded report from a completed witness set, with the complaint-time cutoff."""
    f = frontier(task, history)
    if not f.read or len(f.required) != 4:
        raise ValueError("incomplete causal path")
    channel = next(k for k in ("capture", "retries", "key") if k in f.required)
    control = _single(_requested(history, channel, f.required[channel]) or [])
    activity = _single(_requested(history, "activity", task["session"]) or [])
    cutoff = task["as_of"]
    interval = sorted(
        (e for e in activity["events"] if f.paid["tick"] < e["tick"] <= cutoff), key=lambda e: e["tick"]
    )
    reads = [e for e in interval if e["method"] == "cartservice.GetCart"]
    if not reads:
        raise ValueError("no read-back at complaint time")
    refs = {e["id"] for e in (f.latest, f.paid, f.read, activity, reads[-1], control)}
    if f.clear:
        refs.add(f.clear["id"])
    mechanism, service = "insufficient_evidence", None
    success_at = None
    if channel == "capture":
        if control["capture"] == "complete":
            mechanism, service = "missing_call", "checkoutservice"
    elif channel == "key":
        if control["session"] != task["session"]:
            mechanism, service = "wrong_key", "checkoutservice"
        else:
            success_at = f.clear["tick"]
    else:
        success_at = max(
            (
                row["tick"]
                for row in control["attempts"]
                if f.clear["tick"] < row["tick"] <= cutoff and row["status"] == "OK"
            ),
            default=None,
        )
        if success_at is None:
            mechanism, service = "failed_write", "cartservice"
    if success_at is not None:
        if reads[-1]["tick"] <= success_at:
            raise ValueError("no observation after the clear")
        empty = next((r for r in reads if r["tick"] > success_at and r["lines"] == 0), None)
        add = next(
            (
                e
                for e in interval
                if e["method"] == "cartservice.AddItem"
                and e["status"] == "OK"
                and empty
                and empty["tick"] < e["tick"] < reads[-1]["tick"]
            ),
            None,
        )
        if not reads[-1]["lines"]:
            mechanism = "retry_cleared" if channel == "retries" else "healthy"
        elif add:
            refs.update((empty["id"], add["id"]))
            mechanism = "retry_then_readded" if channel == "retries" else "readded"
        elif activity["since"] <= success_at:
            mechanism, service = "ack_without_effect", "cartservice"
    return {
        "op": "submit",
        "paid": f.paid["request"],
        "latest": f.latest["request"],
        "object": service,
        "mechanism": mechanism,
        "events": sorted(refs),
    }
