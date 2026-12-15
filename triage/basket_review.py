"""Plan and review bounded read-only investigations over immutable basket evidence.

The visible prefix constrains hypotheses. A query may make it impossible to
guarantee completion before it makes completion impossible in every branch.
No evaluation key or hidden future reply is available to the planner.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

from triage.journey_evidence import HISTORIES, common, possible

BUDGET = 3
OPS = ("http", "before", "write", "order", "charge")
_PREFER = ("order", "write", "before", "charge")
_SLOT = re.compile("[0-9a-f]{6}")
_PRODUCT = ["GET", "/product", 200]
_CHECKOUT = ["POST", "/cart/checkout", 200]
_DIRECT = [_PRODUCT, ["POST", "/cart", 500], _CHECKOUT]
_REDIRECT = [_PRODUCT, ["POST", "/cart", 302], ["GET", "/cart", 500], _CHECKOUT]


def _slot(value):
    return type(value) is str and _SLOT.fullmatch(value) is not None


def _tuple(value):
    if isinstance(value, list):
        return tuple(_tuple(x) for x in value)
    return value


def _partition(group, op):
    parts = {}
    for row in group:
        parts.setdefault(row[OPS.index(op)], []).append(row)
    return tuple(tuple(rows) for rows in parts.values())


@lru_cache(maxsize=32)
def _labels(sources):
    """What would be knowable if all available sources were queried?"""
    groups = [HISTORIES]
    for op in sources:
        groups = [sub for group in groups for sub in _partition(group, op)]
    return {row: _tuple(common(group)) for group in groups for row in group}


@dataclass(frozen=True)
class Cost:
    best: int
    worst: int
    next_op: str | None = None


@lru_cache(maxsize=4096)
def _cost(sources, group):
    """Optimal future cost once the target and true failing hop are known."""
    # Stopping with a null is sound only when no still-available observation can
    # change the strongest supported answer, even in another consistent world.
    labels = _labels(sources)
    if len({labels[h] for h in group}) == 1:
        return Cost(0, 0)
    choices = []
    for op in _PREFER:
        if op not in sources:
            continue
        parts = _partition(group, op)
        if len(parts) < 2:
            continue
        future = [_cost(sources, g) for g in parts]
        choices.append(Cost(1 + min(c.best for c in future), 1 + max(c.worst for c in future), op))
    if not choices:
        raise ValueError("no distinguishing source")
    safe = min(choices, key=lambda c: (c.worst, c.best))
    return Cost(min(c.best for c in choices), safe.worst, safe.next_op)


@dataclass(frozen=True)
class State:
    sources: tuple
    target: str | None
    groups: tuple

    def cost(self):
        if self.target:
            return _cost(self.sources, self.groups[0])
        # Each non-http query shows all slots. HTTP is mandatory for the slot
        # reference. Moving it first cannot deprive any policy of an observation.
        branches = [_cost(self.sources, part) for group in self.groups for part in _partition(group, "http")]
        return Cost(1 + min(c.best for c in branches), 1 + max(c.worst for c in branches), "http")

    def after(self, op):
        if op not in self.sources:
            raise ValueError("operation unavailable")
        if op == "http" and not self.target:
            # Already included in cost(). Return the number still needed.
            current = self.cost()
            return Cost(current.best - 1, current.worst - 1)
        # Before HTTP, a future query can target any of the three slots. Since
        # unrelated slots are independent, each outcome is possible for one.
        costs = [
            State(self.sources, self.target, (g,)).cost()
            for group in self.groups
            for g in _partition(group, op)
        ]
        return Cost(min(c.best for c in costs), max(c.worst for c in costs))

    def answer(self):
        if self.cost().worst:
            raise ValueError("missing a distinguishing source")
        return [self.target, *common(self.groups[0])]


def _hops(reply):
    if type(reply) is not dict or set(reply) != {"slot", "hops"} or not _slot(reply["slot"]):
        raise ValueError("invalid HTTP window")
    hops = reply["hops"]
    if hops not in (_DIRECT, _REDIRECT) or any(type(r[2]) is not int for r in hops):
        raise ValueError("invalid frontend chain")
    return reply["slot"], hops[-2][0]


def state(sources, rows):
    if len(rows) > BUDGET:
        raise ValueError("exhausted budget")
    return _observed(sources, rows)


def _observed(sources, rows):
    if (
        not isinstance(sources, (tuple, list))
        or "http" not in sources
        or any(op not in OPS for op in sources)
        or len(sources) != len(set(sources))
        or len(rows) > 2 * BUDGET
    ):
        raise ValueError("invalid operations or exhausted budget")
    sources = tuple(op for op in OPS if op in sources)
    target = hop = slots = None
    observed = {}
    for row in rows:
        op, reply = row["op"], row["reply"]
        if set(row) != {"op", "reply"} or op not in sources:
            raise ValueError("unexpected response")
        if op == "http":
            target, hop = _hops(reply)
        else:
            if type(reply) is not dict or len(reply) != 3 or not all(_slot(slot) for slot in reply):
                raise ValueError("invalid observation windows")
            if slots is not None and slots != set(reply):
                raise ValueError("mismatched windows")
            slots = set(reply)
            for value in reply.values():
                if value is None:
                    raise ValueError("missing observation")
                facts = [None] * 5
                facts[OPS.index(op)] = value
                possible(*facts)
        if reply != observed.setdefault(op, reply):
            raise ValueError("observations changed")
    if slots is None:
        slots = {target}
    if target and target not in slots:
        raise ValueError("missing target")
    groups = []
    for slot in sorted(slots):
        values = [observed[op][slot] if op in observed else None for op in OPS[1:]]
        group = possible(hop if slot == target else None, *values)
        if not target or slot == target:
            groups.append(group)
    return State(sources, target, tuple(groups))


def _valid_answer(answer):
    if type(answer) is not list or len(answer) != 4:
        return False
    slot, hop, added, order = answer
    return (
        (slot is None or _slot(slot))
        and hop in (None, "POST", "GET")
        and type(added) in (bool, type(None))
        and (
            order is None
            or (type(order) is list and len(order) == 2 and all(type(n) is int and n >= 0 for n in order))
        )
    )


def _classify(cost, remaining):
    return "safe" if cost.worst <= remaining else "risky" if cost.best <= remaining else "impossible"


def locate(sources, rows, answer):
    """Distinguish evidence available at decision time from the outcome of that choice."""
    if not _valid_answer(answer):
        raise ValueError("expected [slot, hop, added, items] with optional nulls")
    final = state(sources, rows)
    steps = []
    lost = first = enough = None
    for i, row in enumerate(rows):
        before = state(sources, rows[:i])
        after = state(sources, rows[: i + 1])
        remaining = BUDGET - i - 1
        risk = _classify(before.after(row["op"]), remaining)
        actual = _classify(after.cost(), remaining)
        steps.append(
            {
                "step": i + 1,
                "op": row["op"],
                "before_reply": risk,
                "after_reply": actual,
                "suggested": before.cost().next_op,
            }
        )
        if after.cost().worst == 0 and enough is None:
            enough = i + 1
        if risk != "safe" and lost is None:
            lost = i + 1
        if actual == "impossible" and first is None:
            first = {"step": i + 1, "reason": "exhausted" if risk == "impossible" else "reply_left_gap"}
    if first is None:
        if final.cost().worst:
            first = {"step": len(rows) + 1, "reason": "submitted_early"}
        elif (correct := final.answer()) != answer:
            fields = ["slot", "hop", "added", "order"]
            wrong = [k for k, a, b in zip(fields, correct, answer) if a != b]
            first = {"step": len(rows) + 1, "reason": "unsupported_answer", "fields": wrong}
    return {"first": first, "lost_guarantee": lost, "enough_after": enough, "steps": steps}


def _closed(sources, rows, answer):
    evidence = state(sources, rows)
    ready = not evidence.cost().worst
    warranted = evidence.answer() if ready else answer
    status = ("unchanged" if answer == warranted else "revised") if ready else "missing"
    return {"answer": warranted, "keep": len(rows), "added": [], "status": status}


def _recover(sources, rows, closed, lookup):
    if closed["status"] != "missing":
        return closed.copy()
    for keep in range(len(rows), -1, -1):
        prefix = rows[:keep]
        if state(sources, prefix).cost().worst <= BUDGET - keep:
            break
    else:
        raise ValueError("no guaranteed policy")
    added = []
    while len(prefix) + len(added) < BUDGET:
        op = state(sources, prefix + added).cost().next_op
        if op is None:
            break
        added.append({"op": op, "reply": lookup(op)})
    verified = state(sources, prefix + added).answer()
    return {"answer": verified, "keep": keep, "added": added, "status": "replayed"}


def extend(sources, rows, answer, lookup):
    """Post-run review retaining *all* evidence. This has a separate, additive cost.

    The original investigation is always limited to BUDGET. Extra reads here may
    exceed that total. They are never reported as an in-budget counterfactual.
    """
    if not _valid_answer(answer):
        raise ValueError("invalid answer")
    closed = _closed(sources, rows, answer)
    if closed["status"] != "missing":
        return closed
    added = []
    seen = {row["op"] for row in rows}
    for _ in range(BUDGET):
        op = _observed(sources, rows + added).cost().next_op
        if op is None:
            break
        if op in seen:
            raise ValueError("redundant observation")
        seen.add(op)
        added.append({"op": op, "reply": lookup(op)})
    verified = _observed(sources, rows + added).answer()
    return {"answer": verified, "keep": len(rows), "added": added, "status": "supplemented"}


def _alternatives(decision):
    """A pair of compatible explanations per unresolved field, never the hidden truth."""
    group = decision.groups[0]
    pairs = {}
    for name, i in (("added", 2), ("order", 3)):
        for other in group[1:]:
            if group[0][i] != other[i]:
                pairs[name] = [
                    {"before": list(r[1]), "added": r[2], "order": list(r[3]), "charge": r[4]}
                    for r in (group[0], other)
                ]
                break
    return pairs


def review(sources, rows, answer, lookup):
    diagnostic = locate(sources, rows, answer)
    closed = _closed(sources, rows, answer)
    # This isolated branch replays exactly the retained prefix, without any
    # decision based on replies in the discarded suffix.
    revised = _recover(sources, rows, closed, lookup)
    _observed(sources, rows + revised["added"])
    extras = {r["op"]: r["reply"] for r in revised["added"]}

    # Compare a separate post-run policy. Cache common responses between the
    # two offline comparisons, while measuring the cost of each independently.
    def read_page(op):
        return extras[op] if op in extras else lookup(op)

    supplement = extend(sources, rows, answer, read_page)
    if supplement["answer"] != revised["answer"]:
        raise ValueError("inconsistent results from immutable evidence")
    current = state(sources, rows)
    decision = state(sources, rows[: revised["keep"]] + revised["added"])
    explanation = {
        "prior_hypotheses": len(current.groups[0]) if current.target else None,
        "remaining_hypotheses": len(decision.groups[0]),
        "alternatives": _alternatives(decision),
    }
    return {
        "diagnostic": {**diagnostic, **explanation},
        "original": {"rows": rows, "answer": answer},
        "closed": closed,
        "recovery": revised,
        "supplement": supplement,
        "sources": list(sources),
    }


def compare(tasks, pages, history, answers):
    if not tasks or any(set(tasks) != set(d) for d in (pages, history, answers)):
        raise ValueError("one response required per ticket")
    return {t: review(tasks[t]["sources"], history[t], answers[t], pages[t].__getitem__) for t in tasks}
