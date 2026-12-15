"""Counterfactuals on synthetic, directly visible replies only."""

from copy import deepcopy
from itertools import product

import pytest

from triage.receipt_review import evidence, locate, review

A, B, C = "a12fa7", "007ace", "b9c772"
CHARGE = "paymentservice.Charge"
QUOTE = "shippingservice.GetQuote"
FAIL = "Unavailable"
GUESS = [B, CHARGE, True]


def rpc(slot=B, method=CHARGE):
    return {"op": "rpc", "reply": {"slot": slot, "calls": [[method, FAIL]]}}


def journal(a=("received", "posted"), b=("received",), c=()):
    # Mix order and include a successful neighbor. The RPC identifies the target.
    rows = [{"slot": k, "events": list(v)} for k, v in ((C, c), (A, a), (B, b))]
    return {"op": "journal", "reply": rows}


def coverage(slot=B, scope="complete"):
    return {"op": "coverage:" + slot, "reply": scope}


def unexpected_lookup(op):
    pytest.fail(f"unexpected lookup {op}")


def replay(rows, answer, *expected):
    """Reject lookahead, extra calls, suffix reuse and mutation of the input."""
    original = deepcopy((rows, answer))
    calls = []

    def lookup(op):
        assert len(calls) < len(expected)
        row = expected[len(calls)]
        assert op == row["op"]
        calls.append(row)
        return row["reply"]

    result = review(rows, answer, lookup)
    assert (rows, answer) == original
    assert result["added"] == calls == list(expected)
    assert result["keep"] + len(calls) <= 3
    return result


def query_error(step):
    return {"step": step, "kind": "query", "reason": "insufficient_remaining_lookups"}


def submission(step, reason):
    return {"step": step, "kind": "submit", "reason": reason}


@pytest.mark.parametrize("order", ["rjc", "rcj", "jrc", "jcr"])
@pytest.mark.parametrize(
    "events,scope,posted",
    [
        ([], "complete", False),
        (["received"], "complete", False),
        ([], "sampled", None),
        (["received"], "sampled", None),
        (["posted"], "sampled", True),
        (["received", "posted"], "complete", True),
    ],
)
def test_visible_evidence_in_any_feasible_order(order, events, scope, posted):
    choices = {"r": rpc(), "j": journal(b=events), "c": coverage(scope=scope)}
    rows = [choices[k] for k in order]
    answer = [B, CHARGE, posted]
    assert evidence(rows).answer() == answer
    assert locate(rows, answer) is None
    assert review(rows, answer, unexpected_lookup)["status"] == "unchanged"


@pytest.mark.parametrize(
    "method",
    [
        QUOTE,
        CHARGE,
        "shippingservice.ShipOrder",
        "currencyservice.GetSupportedCurrencies",
    ],
)
def test_posted_is_visible_on_the_target_without_a_third_call(method):
    rows = [journal(c=["posted"]), rpc(C, method)]
    assert evidence(rows).answer() == [C, method, True]
    assert locate(rows, [C, method, True]) is None


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [rpc()],
        [journal()],
        [journal(), coverage()],
        [rpc(), coverage()],
        [rpc(), journal()],
    ],
)
def test_both_rpc_and_journal_are_required_and_a_lucky_guess_is_unsupported(rows):
    before = deepcopy(rows)
    with pytest.raises(ValueError):
        evidence(rows).answer()
    assert locate(rows, GUESS) == submission(len(rows) + 1, "missing_evidence")
    result = review(rows, GUESS)
    assert result["status"] == "insufficient" and result["answer"] == GUESS
    assert result["keep"] == len(rows) and result["added"] == [] and rows == before


@pytest.mark.parametrize(
    "answer,reason",
    [
        ([A, CHARGE, True], "wrong_attempt"),
        ([B, QUOTE, False], "wrong_failed_method"),
        ([B, CHARGE, None], "overlooked_evidence"),
        ([B, CHARGE, True], "contradicts_receipt"),
    ],
)
def test_revise_at_submission_from_original_evidence_without_a_new_call(answer, reason):
    rows = [journal(), coverage(), rpc()]
    result = replay(rows, answer)
    assert result["mark"] == submission(4, reason)
    assert result["status"] == "supported_revision" and result["keep"] == 3
    assert result["answer"] == [B, CHARGE, False]


@pytest.mark.parametrize("guess", [False, True])
def test_no_binary_claim_from_a_sampled_gap_even_if_another_attempt_posted(guess):
    rows = [rpc(), journal(), coverage(scope="sampled")]
    result = replay(rows, [B, CHARGE, guess])
    assert result["mark"] == submission(4, "claim_beyond_capture")
    assert result["status"] == "supported_revision" and result["answer"] == [B, CHARGE, None]


def test_no_future_journal_knowledge_when_a_repeat_might_still_fit():
    prefix = [rpc(), rpc()]
    assert locate(prefix + [journal(b=["posted"])], GUESS) is None
    result = replay(prefix + [journal()], GUESS)
    assert result["mark"] == submission(4, "missing_evidence")
    assert result["status"] == "insufficient" and result["answer"] == GUESS
    # One call left. It can recover a posting but cannot establish a missing receipt.
    result = replay(prefix, GUESS, journal())
    assert result["keep"] == 2 and result["status"] == "insufficient" and result["answer"] == GUESS


def test_unseen_rpc_might_still_identify_the_posted_slot():
    prefix = [journal(), journal()]
    assert locate(prefix + [rpc(A)], [A, CHARGE, True]) is None
    assert locate(prefix + [rpc()], GUESS) == submission(4, "missing_evidence")


def test_preselecting_a_possible_coverage_is_not_a_proven_error_until_the_rpc():
    prefix = [journal(a=[]), coverage(C)]
    assert locate(prefix + [rpc(C)], [C, CHARGE, False]) is None
    assert locate(prefix + [rpc()], GUESS) == submission(4, "missing_evidence")


def test_no_possible_posting_means_a_repeat_already_exhausts_the_budget():
    empty = journal(a=[])
    prefix = [empty, empty]
    # All possible targets require both the RPC and coverage, independently
    # of what the next reply might reveal. The old suffix must be discarded.
    assert locate(prefix, GUESS) == query_error(2)
    for suffix in (rpc(), coverage(A)):
        result = replay(prefix + [suffix], GUESS, rpc(), coverage())
        assert result["mark"] == query_error(2)
        assert result["keep"] == 1 and result["status"] == "replayed"
        assert result["answer"] == [B, CHARGE, False]


def test_budget_errors_against_all_possible_targets_and_posting_patterns():
    """The choice must be doomed in *every* world consistent with the preceding replies."""
    slots = (A, B, C)
    worlds = []
    for target, flags in product(slots, product((False, True), repeat=3)):
        entries = [("received", "posted") if flag else () for flag in flags]
        history = [rpc(target), journal(*entries), *(coverage(s) for s in slots)]
        needed = {"rpc", "journal"}
        if not flags[slots.index(target)]:
            needed.add("coverage:" + target)
        worlds.append(({row["op"]: row["reply"] for row in history}, needed))

    def walk(actual, possible, ops, first):
        rows = [{"op": op, "reply": actual[op]} for op in ops]
        mark = locate(rows, [None, None, None])
        found = mark["step"] if mark and mark["kind"] == "query" else None
        assert found == first, ops
        if len(ops) == 3:
            return
        legal = ["rpc", "journal"]
        if "journal" in ops:
            legal.extend("coverage:" + slot for slot in slots)
        elif "rpc" in ops:
            legal.append("coverage:" + actual["rpc"]["slot"])
        for choice in legal:
            plan = ops + [choice]
            # Check feasibility before narrowing by this query's answer.
            blocked = all(len(needed.difference(plan)) > 3 - len(plan) for _, needed in possible)
            remaining = [(w, n) for w, n in possible if w[choice] == actual[choice]]
            walk(actual, remaining, plan, first or (len(plan) if blocked else None))

    for actual, _ in worlds:
        walk(actual, worlds, [], None)


@pytest.mark.parametrize("capture,posted", [("complete", False), ("sampled", None)])
def test_wrong_slot_after_target_is_known_is_a_replaceable_third_query(capture, posted):
    for wrong_scope in ("complete", "sampled"):
        rows = [journal(), rpc(), coverage(A, wrong_scope)]
        result = replay(rows, GUESS, coverage(B, capture))
        assert result["mark"] == query_error(3)
        assert result["keep"] == 2 and result["status"] == "replayed"
        assert result["answer"] == [B, CHARGE, posted]


def test_replay_spends_only_what_is_needed():
    initial = [None, None, None]
    result = replay([], initial, rpc(), journal(b=["posted"]))
    assert result["mark"] == submission(1, "missing_evidence")
    assert result["keep"] == 0 and result["status"] == "replayed" and result["answer"] == GUESS
    result = replay([], initial, rpc(), journal(), coverage(scope="sampled"))
    assert result["answer"] == [B, CHARGE, None]


@pytest.mark.parametrize(
    "rows",
    [
        [coverage(), rpc(), journal()],  # cannot query a slot revealed only later
        [rpc(), coverage(A), journal()],
        [rpc(), journal(), coverage(scope="unknown")],
        [rpc(), rpc(A)],
        [rpc("no-slot")],
        [rpc(method="unknown")],
        [{"op": "rpc", "reply": {"slot": B, "calls": [[CHARGE, FAIL], [QUOTE, FAIL]]}}],
        [{"op": "rpc", "reply": {"slot": B, "calls": [[CHARGE, "OK"]]}}],
        [journal(b=["posted", "received"])],
        [{"op": "journal", "reply": journal()["reply"][:2]}],
        [{"op": "journal", "reply": journal()["reply"][:1] * 3}],
        [rpc("123456"), journal()],
        [rpc(), journal(), coverage(), coverage()],
    ],
)
def test_reject_illegal_or_contradictory_prefixes(rows):
    with pytest.raises(ValueError):
        review(rows, GUESS, unexpected_lookup)


@pytest.mark.parametrize(
    "bad",
    [
        ["checkoutservice.PlaceOrder", "DeadlineExceeded"],
        [QUOTE, "DeadlineExceeded"],
        [QUOTE, 200],
        [QUOTE, None],
        [QUOTE, []],
        [QUOTE],
        {"method": QUOTE},
    ],
)
def test_another_unavailable_call_cannot_mask_a_corrupt_rpc_entry(bad):
    rows, answer = [journal(b=["posted"])], [None, None, None]
    original = deepcopy((rows, answer))

    def lookup(op):
        assert op == "rpc"
        return {"slot": B, "calls": [bad, [CHARGE, FAIL]]}

    with pytest.raises((ValueError, TypeError, KeyError)):
        review(rows, answer, lookup)
    assert (rows, answer) == original


def test_an_ok_call_before_the_failure_is_valid():
    lookup = {"op": "rpc", "reply": {"slot": B, "calls": [[QUOTE, "OK"], [CHARGE, FAIL]]}}
    result = replay([journal(b=["posted"])], [None, None, None], lookup)
    assert result["status"] == "replayed" and result["answer"] == GUESS


@pytest.mark.parametrize("answer", [[A, CHARGE, 1], [B, CHARGE, "false"], ["other", QUOTE, False], [None]])
def test_no_coercion_of_non_protocol_answers(answer):
    with pytest.raises(ValueError):
        locate([], answer)


@pytest.mark.parametrize("exc", [TimeoutError, ValueError])
def test_failed_replay_is_not_a_comparable_result_and_leaves_no_partial_edits(exc):
    rows, answer = [rpc()], [B, CHARGE, False]
    original = deepcopy((rows, answer))
    calls = []

    def lookup(op):
        calls.append(op)
        if op == "journal":
            return journal()["reply"]
        if exc is TimeoutError:
            raise TimeoutError("offline synthetic timeout")
        return "corrupt"

    with pytest.raises(exc):
        review(rows, answer, lookup)
    assert calls == ["journal", "coverage:" + B]
    assert (rows, answer) == original
