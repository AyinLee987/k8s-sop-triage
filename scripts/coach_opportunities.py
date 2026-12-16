"""Post-hoc limits for already frozen advice. Never subselect a winner's tool messages."""

from __future__ import annotations

from collections import Counter
from typing import NamedTuple

from triage import query_review, tool_coach

_LIMITS = ("all", "before_final", "turns", "both_caps", "exact")
_SIGNALS = {"hint": 1, "multiple_decisions": 2}
_OUTCOMES = ("failed_only", "passed_only", "both", "neither", "unavailable", "no_common", "insufficient")


class Boundary(NamedTuple):
    sent: int
    received: int
    opportunity: bool
    hint: bool


def freeze(messages, rows):
    """Keep counts only. An issue number cannot stand in for the decision that could first see it."""
    hints = {(r["visible_from"], r["issued"]) for r in rows}
    out = []
    sent = received = 0
    for i, msg in enumerate(messages):
        if msg["role"] == "assistant":
            turn = len(out) + 1
            arrivals = tool_coach._arrivals(messages[:i])
            eligible = {
                p["issued"]
                for p, req, _ in arrivals
                if req["function"]["name"] in (*query_review.TOOLS, "fetch_pod_logs")
            }
            matches = {(turn, n) for n in eligible} & hints
            out.append(Boundary(sent, received, bool(eligible), bool(matches)))
            hints -= matches
            sent += len(msg.get("tool_calls") or ())
        elif msg["role"] == "tool":
            received += 1
    if hints or not out or out[-1].sent != sent or out[-1].received != received or sent != received:
        raise ValueError("incomplete advice timeline")
    return tuple(out)


def limits(a, b):
    """Return lengths of intact prefixes. A shared cap can permit unequal numbers of issued requests."""
    left, right = len(a) - 1, len(b) - 1
    stop = min(left, right)
    budget = min(a[-1].sent, b[-1].sent)
    capped = exact = 0
    for i, (x, y) in enumerate(zip(a[:stop], b[:stop], strict=True), 1):
        if max(x.sent, y.sent) <= budget:
            capped = i
        if x.sent == y.sent and x.received == y.received and x.received:
            exact = i
    return {
        "all": (len(a), len(b)),
        "before_final": (left, right),
        "turns": (stop, stop),
        "both_caps": (capped, capped),
        "exact": (exact, exact),
    }


def _side(prefix):
    return sum(r.opportunity for r in prefix), sum(r.hint for r in prefix)


def _compare(a, b, minimum):
    if not a or not b:
        return "no_common"
    chances_a, hints_a = _side(a)
    chances_b, hints_b = _side(b)
    if min(chances_a, chances_b) < minimum:
        return "insufficient"
    if hints_a >= minimum:
        return "both" if hints_b >= minimum else "failed_only"
    return "passed_only" if hints_b >= minimum else "neither"


def _distribution():
    return {signal: dict.fromkeys(_OUTCOMES, 0) for signal in _SIGNALS}


def summarize(questions, screens, labels):
    """Each row compares a nonpassing run with a passing repeat of the *same* question."""
    results = {key: _distribution() for key in _LIMITS}
    totals = Counter(pairs=0, verified=0, longer=0, more_requests=0)
    for group in questions.values():
        failed = [screens[n] for n in group if not labels[n]["passed"]]
        passed = [screens[n] for n in group if labels[n]["passed"]]
        for left in failed:
            for right in passed:
                totals["pairs"] += 1
                if not left["ready"] or not right["ready"]:
                    for limit in results.values():
                        for counts in limit.values():
                            counts["unavailable"] += 1
                    continue
                a, b = left["boundaries"], right["boundaries"]
                totals["verified"] += 1
                totals["longer"] += len(a) > len(b)
                totals["more_requests"] += a[-1].sent > b[-1].sent
                for key, (x, y) in limits(a, b).items():
                    for signal, minimum in _SIGNALS.items():
                        outcome = _compare(a[:x], b[:y], minimum)
                        results[key][signal][outcome] += 1
    return {"totals": dict(totals), "limits": results}
