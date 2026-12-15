"""Exhaust the three-query protocol using only synthetic, immutable observations."""

from collections import Counter, defaultdict
from itertools import product

import pytest

from triage import receipt_review

SLOTS = ("00a111", "00b222", "00c333")
METHOD = "paymentservice.Charge"


def _worlds():
    for target, hits, scopes in product(
        SLOTS, product((False, True), repeat=3), product(("complete", "sampled"), repeat=3)
    ):
        yield {
            "rpc": target,
            "journal": frozenset(slot for slot, hit in zip(SLOTS, hits) if hit),
            **{"coverage:" + slot: scope for slot, scope in zip(SLOTS, scopes)},
        }


def _rows(history):
    """Convert compact reply keys to the wire format only when testing the implementation."""
    rows = []
    for op, reply in history:
        if op == "rpc":
            reply = {"slot": reply, "calls": [[METHOD, "Unavailable"]]}
        elif op == "journal":
            reply = [
                {"slot": s, "events": ["received", "posted"] if s in reply else ["received"]} for s in SLOTS
            ]
        rows.append({"op": op, "reply": reply})
    return rows


def _complete(observed, world):
    return (
        "rpc" in observed
        and "journal" in observed
        and (world["rpc"] in world["journal"] or "coverage:" + world["rpc"] in observed)
    )


def _answer(world):
    target = world["rpc"]
    posted = target in world["journal"]
    if not posted and world["coverage:" + target] == "sampled":
        posted = None
    return [target, METHOD, posted]


def _solve(history, worlds, frontier, paths):
    """Return (possible in some world, guaranteed by a single adaptive policy)."""
    paths[history] = worlds
    observed = dict(history)
    if len(history) == 3:
        # Only score leaves. A sampled stream also completes the lookup, with answer unknown.
        successes = [_complete(observed, w) for w in worlds]
        return any(successes), all(successes)

    visible = SLOTS if "journal" in observed else (observed["rpc"],) if "rpc" in observed else ()
    actions = ["rpc", "journal", *("coverage:" + s for s in visible)]
    possible = guaranteed = False
    for op in actions:  # repeats are legal and cost a full query
        groups = defaultdict(list)
        for world in worlds:
            groups[world[op]].append(world)
        # A continuation can vary with the reply, never with a hidden distinction inside a group.
        branches = [_solve(history + ((op, reply),), group, frontier, paths) for reply, group in groups.items()]
        can = any(success for success, _ in branches)
        sure = all(wins for _, wins in branches)
        frontier[history, op] = "safe" if sure else "risk" if can else "blocked"
        possible |= can
        guaranteed |= sure
    return possible, guaranteed


@pytest.fixture(scope="module")
def model():
    worlds = list(_worlds())
    assert len(worlds) == 192
    frontier, paths = {}, {}
    assert _solve((), worlds, frontier, paths) == (True, True)
    return frontier, paths


def test_opportunity_for_every_visible_prefix_and_legal_next_lookup(model):
    frontier, _ = model
    assert Counter(len(history) for history, op in frontier) == {0: 2, 1: 49, 2: 547}
    assert Counter(frontier.values()) == {"safe": 186, "risk": 72, "blocked": 340}
    for (history, op), expected in frontier.items():
        rows = _rows(history)
        assert receipt_review.opportunity(rows, op) == expected, (rows, op)


def _run(policy, history, world, submission, keep, frontier):
    actual = []

    def lookup(op):
        prefix = history[:keep] + tuple(actual)
        assert not _complete(dict(prefix), world)
        assert len(prefix) < 3 and frontier[prefix, op] == "safe"
        actual.append((op, world[op]))
        return _rows(actual[-1:])[0]["reply"]

    rows = _rows(history)
    result = policy(rows, submission.copy(), lookup)
    assert rows == _rows(history)
    assert result["keep"] == keep and result["added"] == _rows(actual)
    assert _complete(dict(history[:keep] + tuple(actual)), world)
    assert result["answer"] == _answer(world)
    return result


def test_interception_and_recovery_for_every_submission_point(model):
    frontier, paths = model
    winning = {h for (h, op), label in frontier.items() if label == "safe"}
    changed_successes = total = 0
    for history, worlds in paths.items():
        n = len(history)
        # Interception cannot wait for the next reply. Recovery first checks
        # whether this particular path succeeded despite taking a risk.
        first = next((i for i, (op, _) in enumerate(history) if frontier[history[:i], op] != "safe"), n)
        latest = max(i for i in range(n + 1) if history[:i] in winning)
        for world in worlds:
            total += 1
            complete = _complete(dict(history), world)
            submission = _answer(world) if complete else [None] * 3
            saved = _run(
                receipt_review.recover, history, world, submission, n if complete else latest, frontier
            )
            assert saved["status"] == ("unchanged" if complete else "replayed")
            early = _run(receipt_review.intercept, history, world, submission, first, frontier)
            if first < n:
                assert early["status"] == "prevented" and early["mark"]["step"] == first + 1
                assert early["mark"]["reason"] == frontier[history[:first], history[first][0]]
                if complete:
                    assert early["added"] != _rows(history[first:])
                    changed_successes += 1
    assert total == 192 * (1 + 2 + 8 + 36)  # lengths zero through three, repeats included
    assert changed_successes == 408  # counted per world and action sequence, not a production rate


def test_wrong_field_after_complete_evidence_needs_no_queries(model):
    frontier, paths = model
    for history, worlds in paths.items():
        policies = [receipt_review.recover]
        # A risky path triggers intervention before the original answer exists.
        if all(frontier[history[:i], op] == "safe" for i, (op, _) in enumerate(history)):
            policies.append(receipt_review.intercept)
        for world in worlds:
            if not _complete(dict(history), world):
                continue
            answer = _answer(world)
            wrong = [
                next(s for s in SLOTS if s != answer[0]),
                "shippingservice.GetQuote",
                answer[2] is not True,
            ]
            for field in range(3):
                submission = answer.copy()
                submission[field] = wrong[field]
                for policy in policies:
                    result = _run(policy, history, world, submission, len(history), frontier)
                    assert result["status"] == "supported_revision" and result["added"] == []
