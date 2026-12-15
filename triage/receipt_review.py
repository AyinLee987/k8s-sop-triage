"""Visible evidence only, for a three-query synthetic checkout review.

This module never reads a ticket store, control variant, hidden outcome or future
reply. Payment confirmation is a separate question from the failed RPC method.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

BUDGET = 3
SLOT = re.compile(r"[0-9a-f]{6}")
METHODS = {
    "shippingservice.GetQuote",
    "paymentservice.Charge",
    "shippingservice.ShipOrder",
    "currencyservice.GetSupportedCurrencies",
}


@dataclass(frozen=True)
class Evidence:
    slot: str | None = None
    failure: str | None = None
    posted: bool | None = None
    required: tuple[str, ...] = ("rpc", "journal")
    slots: tuple[str, ...] = ()
    pending: tuple[str, ...] = ()

    def answer(self):
        if self.required:
            raise ValueError("required evidence missing")
        return [self.slot, self.failure, self.posted]


def _valid(slot):
    return isinstance(slot, str) and SLOT.fullmatch(slot) is not None


def evidence(rows):
    """Return the lower bound on additional lookups. A missing receipt is not a negative."""
    target = failure = None
    ledger = None
    scopes = {}
    observed = {}
    for row in rows:
        op, data = row["op"], row["reply"]
        if op in observed and observed[op] != data:
            raise ValueError("contradictory results")
        observed[op] = data
        if op == "rpc":
            target = data["slot"]
            if not isinstance(data["calls"], list) or any(
                not isinstance(call, list)
                or len(call) != 2
                or not isinstance(call[0], str)
                or not call[0]
                or call[1] not in ("OK", "Unavailable")
                for call in data["calls"]
            ):
                raise ValueError("invalid RPC record")
            errors = [method for method, status in data["calls"] if status == "Unavailable"]
            if not _valid(target) or len(errors) != 1 or errors[0] not in METHODS:
                raise ValueError("ambiguous RPC boundary")
            failure = errors[0]
        elif op == "journal":
            if not isinstance(data, list) or len(data) != 3:
                raise ValueError("incomplete receipt windows")
            ledger = {}
            for entry in data:
                slot, events = entry["slot"], entry["events"]
                if (
                    not _valid(slot)
                    or slot in ledger
                    or events not in ([], ["received"], ["received", "posted"], ["posted"])
                ):
                    raise ValueError("malformed receipt window")
                ledger[slot] = events
        elif op.startswith("coverage:"):
            slot = op.removeprefix("coverage:")
            if slot not in (ledger or {}) and slot != target:
                raise ValueError("unseen receipt window")
            if data not in ("complete", "sampled"):
                raise ValueError("invalid capture scope")
            scopes[slot] = data
        else:
            raise ValueError("unsupported lookup")

    slots = tuple(sorted(ledger or {}))
    required = []
    if target is None:
        required.append("rpc")
    if ledger is None:
        required.append("journal")
    posted = None
    if ledger is not None and target is not None:
        if target not in ledger:
            raise ValueError("missing attempt in journal")
        events = ledger[target]
        if "posted" in events:
            posted = True
        elif target not in scopes:
            required.append("coverage:" + target)
        elif scopes[target] == "complete":
            posted = False
        # A sampled receipt stream without a posting cannot establish either result.
    # A receipt may be missing in any as-yet unseen window. The placeholder is never queryable.
    candidates = (target,) if target is not None else slots or ("unseen",)
    pending = tuple(s for s in candidates if s not in scopes and (ledger is None or "posted" not in ledger[s]))
    return Evidence(target, failure, posted, tuple(required), slots, pending)


def validate_answer(answer):
    if (
        not isinstance(answer, list)
        or len(answer) != 3
        or not (answer[0] is None or _valid(answer[0]))
        or not (answer[1] is None or isinstance(answer[1], str) and answer[1] in METHODS)
        or type(answer[2]) not in (bool, type(None))
    ):
        raise ValueError("expected [slot, failed method, posted] or nulls")


def opportunity(rows, op):
    """Can the evidence still be obtained after committing to op, before seeing its reply?

    Each missing source costs one call. At most one scope is needed after learning
    the target. Its cost is certain iff every possible target visibly lacks a posting
    and still lacks coverage. Otherwise distinguish possible from guaranteed completion.
    """
    if len(rows) >= BUDGET or not isinstance(op, str):
        raise ValueError("no remaining lookup or invalid operation")
    state = evidence(rows)
    need = sum(k in state.required and op != k for k in ("rpc", "journal"))
    pending = set(state.pending)
    if op not in ("rpc", "journal"):
        window = op.removeprefix("coverage:")
        if window == op or window not in (state.slot, *state.slots):
            raise ValueError("invalid or unseen window")
        pending.discard(window)
    possible_targets = 1 if state.slot is not None else len(state.slots)
    certain = bool(state.slots) and len(pending) == possible_targets
    remaining = BUDGET - len(rows) - 1
    if need + int(certain) > remaining:
        return "blocked"
    return "risk" if need + int(bool(pending)) > remaining else "safe"


def locate(rows, answer):
    """Step numbers are one-based. Do not attribute a belief to the first tool that mentioned it."""
    validate_answer(answer)
    if len(rows) > BUDGET:
        raise ValueError("over budget")
    first = None
    for i, row in enumerate(rows):
        if first is None and opportunity(rows[:i], row["op"]) == "blocked":
            first = {"step": i + 1, "kind": "query", "reason": "insufficient_remaining_lookups"}
    facts = evidence(rows)
    if first is not None:
        return first
    slot, failure, posted = answer
    if facts.slot is not None and slot != facts.slot:
        reason = "wrong_attempt"
    elif facts.failure is not None and failure != facts.failure:
        reason = "wrong_failed_method"
    elif facts.required:
        reason = "missing_evidence"
    elif posted is facts.posted:
        return None
    elif facts.posted is None:
        reason = "claim_beyond_capture"
    elif posted is None:
        reason = "overlooked_evidence"
    else:
        reason = "contradicts_receipt"
    return {"step": len(rows) + 1, "kind": "submit", "reason": reason}


def review(rows, answer, lookup=None):
    """Use observed evidence first. A replacement query discards its entire old suffix.

    A failed or underdetermined branch is never allowed to change the original.
    lookup is a bounded callback, not the source of the original evaluation label.
    """
    mark = locate(rows, answer)
    result = {"mark": mark, "added": [], "keep": len(rows), "answer": answer, "status": "unchanged"}
    if mark is None:
        return result
    current = evidence(rows)
    if not current.required:
        result.update(status="supported_revision", answer=current.answer())
        return result
    result["status"] = "insufficient"
    if lookup is None:
        return result
    return _finish(rows, result, mark["step"] - 1, lookup)


def _finish(rows, result, kept, lookup):
    """Discard the whole suffix. Do not pass it to the follow-up policy."""
    result["keep"] = kept
    branch = rows[:kept]
    for _ in range(BUDGET - kept):
        state = evidence(branch)
        if not state.required:
            break
        op = state.required[0]
        row = {"op": op, "reply": lookup(op)}
        branch.append(row)
        result["added"].append(row)
    verified = evidence(branch)
    if not verified.required:
        result.update(status="replayed", answer=verified.answer())
    return result


def recover(rows, answer, lookup):
    """After submission, choose the latest prefix from which all outcomes are resolvable.

    The observed ending determines whether to replay, not which answers to provide on
    the new branch. Keep the original error marker even if the restart is earlier.
    """
    result = review(rows, answer)
    if result["status"] != "insufficient":
        return result
    for kept in range(min(len(rows), BUDGET - 1), -1, -1):
        prefix = rows[:kept]
        state = evidence(prefix)
        if opportunity(prefix, state.required[0]) == "safe":
            return _finish(rows, result, kept, lookup)
    raise ValueError("no valid restart")


def intercept(rows, answer, lookup):
    """Conservative comparison arm. Intervene before a query would lose guaranteed completion.

    The detector receives only the already observed prefix and the next proposed operation.
    It can intervene even on a run that would ultimately have succeeded by chance.
    """
    if len(rows) > BUDGET:
        raise ValueError("over budget")
    for n, proposed in enumerate(rows):
        prefix = rows[:n]
        possible = opportunity(prefix, proposed["op"])
        if possible == "safe":
            continue
        mark = {"step": n + 1, "kind": "budget_warning", "reason": possible}
        branch = _finish(prefix, {"mark": mark, "added": []}, n, lookup)
        if "answer" not in branch:
            raise ValueError("invalid preventive intervention")
        branch["status"] = "prevented"
        return branch
    return review(rows, answer, lookup)
