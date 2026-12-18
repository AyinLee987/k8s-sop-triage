"""Prefix-only decisions for the four-query shopping investigation protocol.

No file access or evaluator imports. Each query yields a different mandatory witness.
The earliest provably wasted query can be located without access to future replies.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


class InsufficientEvidence(ValueError):
    """The witness is incomplete or unsupported. Preserve the recorded decision."""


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


def changed_fields(original, expected):
    """Compare submissions under the contract. Event order carries no meaning.

    Repeated event IDs are invalid even when the distinct IDs agree. A missing
    required field differs from an explicit null. Do not emit unknown key names.
    """
    changed = {k for k in expected if k not in original or original[k] != expected[k]}
    if original.keys() - expected.keys():
        changed.add("extra_fields")
    events = original.get("events")
    if (
        isinstance(events, list)
        and len(events) == len(expected["events"])
        and all(isinstance(value, str) for value in events)
        and sorted(events) == sorted(expected["events"])
    ):
        changed.discard("events")
    return sorted(changed)


def locate(task, rows):
    """Report the first decision incompatible with the required public witnesses.

    A query made before its prerequisite is visible is ambiguous. Refuse to blame
    an earlier valid action just because the usual ordering would be different.
    """
    if task.get("prompt_revision") != 3:
        # Historical retries did not attest the original request argument.
        return {"step": None, "issue": "legacy_evidence"}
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
        if (
            set(req) != {"op", "value"}
            or not isinstance(op, str)
            or op not in task["tools"]
            or not isinstance(req["value"], str)
            or not re.fullmatch("[0-9a-f]{24}", req["value"])
        ):
            return {"step": index + 1, "issue": "invalid_query"}
        if op in seen:
            return {"step": index + 1, "issue": "duplicate_query"}
        if op not in f.required:
            if f.read is None:
                return {"step": index + 1, "issue": "unresolved_prerequisite"}
            return {"step": index + 1, "issue": "wrong_evidence_channel"}
        if f.required[op] != req.get("value"):
            return {"step": index + 1, "issue": "wrong_order" if op == "trace" else "wrong_scope"}
        if index == len(rows) - 1 and "reply" not in row:
            return {"step": None, "issue": "awaiting_result"}
        if not row["reply"].get("matches"):
            return {"step": index + 1, "issue": "unavailable_result"}
        seen.add(op)
    raise ValueError("no final decision")


def pending(task, history, request):
    """Review the first provable problem through this draft, using public receipts.

    The caller supplies the original unmodified protocol and verified replies
    from a single episode. No reply to the draft is accepted. A clear result
    only describes the prefix under this exact four-query contract.
    """
    unknown = {"state": "abstain", "step": None, "issue": "incomplete_evidence"}
    try:
        if (
            task.get("version") != "cart-timeline-v2"
            or task.get("prompt_revision") != 3
            or task.get("query_limit") != 4
            or type(history) not in (list, tuple)
            or len(history) > 4
            or any(
                set(r) != {"request", "reply"}
                or (isinstance(r["request"], dict) and r["request"].get("op") == "submit")
                for r in history
            )
        ):
            return unknown
        prefix = [*history, {"request": request}]
        finding = locate(task, prefix)
        issue = finding["issue"]
        clear = {"state": "clear", "step": None, "issue": None}
        if issue == "awaiting_result":
            return clear
        if issue in ("unresolved_prerequisite", "unavailable_result", "legacy_evidence"):
            return {"state": "abstain", "step": None, "issue": issue}
        if issue in ("wrong_paid_reference", "wrong_latest_reference", "check_submission"):
            expected = conclude(task, history)
            fields = changed_fields(request, expected)
            if not fields:
                return clear
            if issue == "check_submission":
                issue = "submission_difference"
            return {"state": "flag", "step": len(prefix), "issue": issue, "fields": fields}
        return {"state": "flag", **finding}
    except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError):
        return unknown


def next_query(task, history):
    f = frontier(task, history)
    for op, value in f.required.items():
        if _requested(history, op, value) is None:
            return {"op": op, "value": value}
    return None


def _retry_success(clear, control, cutoff):
    attempts = control.get("attempts")
    if clear.get("status") != "FailedPrecondition" or not isinstance(attempts, list):
        raise InsufficientEvidence("unknown failure or missing retry report")
    successes = []
    for row in attempts:
        if not isinstance(row, dict) or type(row.get("tick")) is not int:
            raise InsufficientEvidence("invalid retry timestamp")
        if row["tick"] > cutoff:
            continue
        if (
            row["tick"] <= clear["tick"]
            or row.get("method") != "cartservice.EmptyCart"
            or row.get("status") not in ("OK", "FailedPrecondition")
            or row.get("session", control["session"]) != control["session"]
        ):
            raise InsufficientEvidence("uncertain retry scope or result")
        if row["status"] == "OK":
            successes.append(row["tick"])
    return max(successes, default=None)


def _check_read(row):
    if row.get("status") != "OK" or type(row.get("lines")) is not int or row["lines"] < 0:
        raise InsufficientEvidence("cart read is not an observation")


def conclude(task, history):
    """Infer a bounded report from a completed witness set, with the complaint-time cutoff."""
    if task.get("prompt_revision") != 3:
        raise InsufficientEvidence("unsupported evidence revision")
    f = frontier(task, history)
    if not f.read or len(f.required) != 4:
        raise ValueError("incomplete causal path")
    channel = next(k for k in ("capture", "retries", "key") if k in f.required)
    control = _single(_requested(history, channel, f.required[channel]) or [])
    activity = _single(_requested(history, "activity", task["session"]) or [])
    cutoff = task["as_of"]
    if type(activity.get("since")) is not int or not isinstance(activity.get("events"), list):
        raise InsufficientEvidence("missing activity coverage")
    interval = sorted(
        (e for e in activity["events"] if activity["since"] <= e["tick"] <= cutoff and e["tick"] > f.paid["tick"]),
        key=lambda e: e["tick"],
    )
    reads = [e for e in interval if e["method"] == "cartservice.GetCart"]
    if not reads:
        raise InsufficientEvidence("no read-back at complaint time")
    _check_read(f.read)
    for row in reads:
        _check_read(row)
    refs = {e["id"] for e in (f.latest, f.paid, f.read, activity, reads[-1], control)}
    if f.clear:
        refs.add(f.clear["id"])
    mechanism, service = "insufficient_evidence", None
    success_at = None
    if channel == "capture":
        if control["capture"] == "complete":
            mechanism, service = "missing_call", "checkoutservice"
    else:
        session = control.get("session")
        if not isinstance(session, str) or not re.fullmatch("[0-9a-f]{24}", session):
            raise InsufficientEvidence("the first clear has no verified session")
        if session != f.read["session"]:
            mechanism, service = "wrong_key", "checkoutservice"
        elif channel == "key":
            success_at = f.clear["tick"]
        else:
            success_at = _retry_success(f.clear, control, cutoff)
            if success_at is None:
                mechanism, service = "failed_write", "cartservice"
    if success_at is not None:
        after = [r for r in reads if r["tick"] > success_at]
        if not after:
            raise InsufficientEvidence("no observation after the clear")
        adds = [e for e in interval if e["method"] == "cartservice.AddItem" and e["tick"] >= success_at]
        if adds:
            # Seeing an addition proves neither that the old cart was empty nor
            # that its previous contents survived. Require both bracketing reads.
            prior = [r for r in after if r["tick"] < adds[0]["tick"]]
            if (
                prior and prior[-1]["lines"] == 0
                and all(e.get("status") == "OK" for e in adds)
                and adds[-1]["tick"] < after[-1]["tick"] and after[-1]["lines"] > 0
            ):
                refs.update((prior[-1]["id"], adds[0]["id"]))
                mechanism = "retry_then_readded" if channel == "retries" else "readded"
        elif not after[-1]["lines"]:
            mechanism = "retry_cleared" if channel == "retries" else "healthy"
        elif activity["since"] <= success_at and all(r["lines"] == f.read["lines"] for r in after):
            mechanism, service = "ack_without_effect", "cartservice"
    return {
        "op": "submit",
        "paid": f.paid["request"],
        "latest": f.latest["request"],
        "object": service,
        "mechanism": mechanism,
        "events": sorted(refs),
    }
