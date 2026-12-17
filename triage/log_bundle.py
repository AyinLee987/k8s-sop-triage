"""Spend a single local excerpt on whole request witnesses and new message shapes.

This module ranks coordinates only. Use retained_requests.inspect on the complete
record first. Never reparse selected lines as a new page of evidence.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from triage import log_excerpt, log_investigation, log_preview

SCOPES = ("pool", "bridge", "all")
# Each R opportunity selects a whole group. C selects one new message shape.
SCHEDULES = {"sparse": "RCCC", "balanced": "RC", "requests": "R"}


@dataclass(frozen=True, slots=True, repr=False)
class _Choice:
    kind: str
    number: int
    indexes: tuple
    ms: float


@dataclass(frozen=True, slots=True, repr=False)
class _Source:
    lines: tuple
    first: frozenset
    order: tuple
    pool: frozenset
    requests: tuple
    n: int
    cap: int
    sources: tuple

    def cost(self, key):
        p, i = key
        return 1 + len(log_excerpt._cite(p, i, self.lines[p][i]).encode("utf8"))

    def shape(self, key):
        p, i = key
        return log_preview._profile(self.lines[p][i])[:2]


def prepare(bodies, requests, n, *, cap):
    """Freeze the common 'diverse' pool and its order before any cross-page ranking."""
    options = log_investigation.candidates(bodies, n, byte_cap=cap)
    lines = tuple(body.splitlines() for body in bodies)
    first = frozenset(
        (p, i) for p, group in enumerate(lines) for i in range(max(0, len(group) - n), len(group))
    )
    ordered = []
    for option in options:
        p = option.index
        for rank, i in enumerate(log_excerpt._order(option, bodies[p], lines[p], n, cap)):
            important = log_preview._profile(lines[p][i])[0]
            ordered.append((not important, rank, p, i))
    order = tuple((p, i) for _, _, p, i in sorted(ordered))
    return _Source(lines, first, order, frozenset(order), tuple(requests), n, cap, log_excerpt._sources(bodies))


def _groups(source, scope):
    """Keep witnesses on their original pages. A different page may only offer its own complete alternative."""
    seen = set()
    already_paired = set()
    paired = set()
    blocked = set()
    pairs = {}
    timed = {}

    def prefer(options, key, indexes, kind, ms):
        cost = sum(source.cost(k) for k in indexes)
        order = (len(indexes), cost, indexes)
        if key not in options or order < options[key][0]:
            options[key] = (order, _Choice(kind, key, indexes, ms))

    for item in source.requests:
        number = item.number
        completed = {(item.page, i) for i in item.done}
        errors = {(item.page, i) for i in item.error}
        if completed & source.first:
            seen.add(number)
        if item.error:
            paired.add(number)
            if completed & source.first and errors & source.first:
                already_paired.add(number)
                continue
            missing = [group for group in (completed, errors) if not group & source.first]
            # A bridge must actually show one of the original anchors. Two
            # cheaper copies outside the pool are not sufficient.
            if scope == "pool":
                variants = [[group & source.pool for group in missing]]
            elif scope == "bridge" and len(missing) == 2:
                a, b = missing
                variants = [[a & source.pool, b], [a, b & source.pool]]
            else:
                variants = [missing]
            for groups in variants:
                if all(groups):
                    need = tuple(sorted(min(g, key=lambda k: (source.cost(k), k)) for g in groups))
                    prefer(pairs, number, need, "pair", item.ms)
        else:
            choices = completed if scope == "all" else completed & source.pool
            for pos in sorted(choices - source.first):
                prefer(timed, number, (pos,), "time", item.ms)
    for item in source.requests:
        if item.number in paired:
            blocked.update((item.page, i) for i in (*item.done, *item.error))
    # Group by identity first. Never spend a timed slot on a pair fragment.
    eligible = [pairs[k] for k in pairs.keys() - already_paired]
    ordered = [row for _, row in sorted(eligible, key=lambda v: v[0])]
    durations = [timed[k][1] for k in timed.keys() - seen - paired]
    ordered.extend(sorted(durations, key=lambda v: (-v.ms, v.indexes)))
    return ordered, blocked


def choose(source, *, scope, schedule):
    """Whole groups consume their real lines and bytes, including the source references."""
    if type(scope) is not str or scope not in SCOPES or type(schedule) is not str or schedule not in SCHEDULES:
        raise ValueError("invalid retained log schedule")
    requests, blocked = _groups(source, scope)
    pending = iter(requests)
    context = iter(key for key in source.order if key not in blocked)
    seen = {source.shape(k) for k in source.first}
    chosen = set()
    remain = source.cap + 1
    skipped = 0

    def take(keys):
        nonlocal remain, skipped
        fresh = set(keys) - chosen
        if not fresh or len(chosen) + len(fresh) > 2 * source.n:
            return False
        cost = sum(source.cost(k) for k in fresh)
        if cost > remain:
            skipped += 1
            return False
        remain -= cost
        chosen.update(fresh)
        seen.update(source.shape(k) for k in fresh)
        return True

    def request():
        return any(take(group.indexes) for group in pending)

    def shape():
        return any(source.shape(k) not in seen and take((k,)) for k in context)

    order = SCHEDULES[schedule]
    turn = 0
    while len(chosen) < 2 * source.n:
        first, other = (request, shape) if order[turn % len(order)] == "R" else (shape, request)
        if not first() and not other():
            break
        turn += 1
    indexes = tuple(sorted(chosen))
    payload = "\n".join(log_excerpt._cite(p, i, source.lines[p][i]) for p, i in indexes).encode("utf8")
    if len(payload) > source.cap or (chosen and len(payload) != source.cap - remain):
        raise ValueError("invalid grouped excerpt size")
    return log_excerpt.Excerpt(indexes, len(payload), skipped, source.sources, sha256(payload).digest())
