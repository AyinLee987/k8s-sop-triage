"""Invited whole-prefix self-reports must identify the original tool turn and every tied action."""

import json
from copy import deepcopy

import pytest
from drift_first_self_replay import audit
from test_drift_first_verified import _example
from test_drift_verified_prompt import _boundaries
from test_endpoint_query import ADDRESS, BAD_IP, IP, query
from test_tool_localization_query import _raw

from scripts import drift_stream_replay
from triage import decision_drift
from triage import drift_self_review as check


def _claim(turn, *items):
    return json.dumps(
        {
            "turn": turn,
            "issues": [{"position": pos, "kind": kind, "receipt": ref} for pos, kind, ref in items],
        }
    )


_A = (1, "address_index", 2)
_B = (2, "metadata_path", 1)
_ONE = (1, "address_index", 1)


def _start(actor, rows):
    sent = [*deepcopy(rows), check.first_question()]
    finish = actor.begin_first_self_review(rows, compacted=False, sent=sent, request_id="private-A")
    assert callable(finish)
    sent.clear()
    return finish


def _ask(actor, rows, body):
    before = deepcopy((rows, actor.current, actor.first_verified))
    finish = _start(actor, rows)
    result = finish(body, request_id="private-A")
    assert finish(_claim(1, _A, _B), request_id="private-A") is None
    assert before == (rows, actor.current, actor.first_verified)
    assert result and not any(
        x in json.dumps(result) for x in ("private", "boutique", "request-", "metadata.")
    )
    return result


def test_first_adds_reply_only_tie_to_earlier_draft_and_accepts_any_item_order():
    actor, rows, _ = next(_boundaries(_example()["messages"]))
    assert [i["issued"] for i in actor.first_verified] == [2]
    right = _ask(actor, rows, _claim(1, _B, _A))
    assert right["exact_first"] and right["first_turn"] == right["reported_turn"] == 1
    assert right["paired_matches"] == right["first_issued"] == [1, 2]
    assert [i["verified_by"] for i in right["matched"]] == ["reply", "draft"]
    one = _ask(actor, rows, _claim(1, _A))
    assert one["paired_matches"] == [1] and one["missed"][0]["issued"] == 2 and not one["exact_first"]
    for ref in (1, None):
        wrong = _ask(actor, rows, _claim(1, (1, "address_index", ref), _B))
        assert len(wrong["matched"]) == 2 and wrong["paired_matches"] == [2] and not wrong["exact_first"]
    wrong_kind = _ask(actor, rows, _claim(1, (1, "other", 2), _B))
    assert wrong_kind["position_only"] and not wrong_kind["exact_first"]


def test_most_recent_real_error_is_not_a_first_match_even_when_the_kind_and_receipt_are_correct():
    msgs = _raw([query(ADDRESS)], [query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)], [query(ADDRESS)])[
        "messages"
    ]
    for n, (actor, rows, _) in enumerate(_boundaries(msgs), 1):
        if n == 1:
            empty = _ask(actor, rows, _claim(None))
            assert empty["exact_first"] is None and empty["first_turn"] is None
            extra = _ask(actor, rows, _claim(1, _ONE))
            assert (
                extra["exact_first"] is None and extra["reported_turn"] == 1 and extra["reported_count"] == 1
            )
            continue
        right = _ask(actor, rows, _claim(2, _ONE))
        assert right["through_turn"] == n and right["exact_first"] and right["paired_matches"] == [2]
        empty = _ask(actor, rows, _claim(None))
        assert empty["exact_first"] is False and empty["missed"][0]["issued"] == 2
        if n >= 3:
            late = _ask(actor, rows, _claim(3, _ONE))
            assert late["reported_turn"] == 3 and not late["exact_first"] and not late["matched"]
            assert late["missed"][0]["issued"] == 2
    totals = audit(msgs)
    assert totals["first_before_latest"] == totals["last_no_finding"] == 1
    assert totals["last_exact"] == totals["latest_exact"] == 0


def test_extra_claim_is_not_an_exact_match_and_later_slots_use_their_own_batch_size():
    msgs = _raw([query(IP, err=BAD_IP), query(ADDRESS)], [query(ADDRESS)])["messages"]
    steps = _boundaries(msgs)
    next(steps)
    actor, rows, _ = next(steps)
    # Compute receipt order without assuming the fixture wrote system messages.
    i = next(i for i, row in enumerate(rows) if row["role"] == "assistant")
    ref = 1 if rows[i]["tool_calls"][0]["id"] == rows[i + 1]["tool_call_id"] else 2
    extra = _ask(actor, rows, _claim(1, (1, "address_index", ref), (2, "other", 3 - ref)))
    assert extra["paired_matches"] == [1] and extra["unverified"] and not extra["exact_first"]
    assert _ask(actor, rows, _claim(2, (2, "other", 1)))["state"] == "invalid"


@pytest.mark.parametrize(
    "damage", ["annotated", "absent", "changed", "extra", "old", "compacted", "prompt", "empty_key"]
)
def test_only_the_complete_unannotated_prefix_with_the_exact_first_question(damage):
    actor, rows, noted = next(_boundaries(_example()["messages"]))
    sent = [*deepcopy(rows), check.first_question()]
    if damage == "annotated":
        sent = [*noted, check.first_question()]
    elif damage == "absent":
        sent = None
    elif damage == "changed":
        sent[-2]["content"] += "other"
    elif damage == "extra":
        sent.insert(0, deepcopy(rows[0]))
    elif damage == "old":
        sent[-1] = check.question(with_receipts=True)
    elif damage == "prompt":
        sent[-1]["content"] += "answer"
    assert (
        actor.begin_first_self_review(
            rows, compacted=damage == "compacted", sent=sent, request_id="" if damage == "empty_key" else "A"
        )
        is None
    )
    assert _ask(actor, rows, _claim(1, _A, _B))["exact_first"]


@pytest.mark.parametrize(
    "body",
    [
        None,
        "",
        b"{}",
        "[]",
        _claim(None, _A),
        _claim(1),
        _claim(0, _A),
        _claim(True, _A),
        _claim(2, _A),
        _claim(1, _A, _A),
        _claim(1, (1, "invalid_code", 1)),
        _claim(1, (True, "other", 1)),
        _claim(1, (1, "other", True)),
        _claim(1, (1, "other", 3)),
        _claim(1, _A)[:-1] + ', "turn":1}',
        _claim(1, _A)[:-1] + ', "extra":false}',
    ],
)
def test_invalid_does_not_mean_no_findings_and_always_consumes_first_answer(body):
    actor, rows, _ = next(_boundaries(_example()["messages"]))
    result = _ask(actor, rows, body)
    assert result["state"] == ("absent" if body is None else "invalid")
    assert result["first_issued"] == [1, 2] and "exact_first" not in result


def test_request_id_mismatch_and_old_branch():
    steps = _boundaries(_raw([query(IP, err=BAD_IP)], [query(ADDRESS)])["messages"])
    actor, rows, _ = next(steps)
    finish = _start(actor, rows)
    assert finish(_claim(1, _ONE), request_id="private-B") is None
    assert finish(_claim(1, _ONE), request_id="private-A") is None
    original = _start(actor, rows)
    actor, _, _ = next(steps)
    assert (
        actor.begin_first_self_review(
            rows, compacted=False, sent=[*rows, check.first_question()], request_id="A"
        )
        is None
    )
    assert original(_claim(1, _ONE), request_id="private-A")["through_turn"] == 1


@pytest.mark.parametrize("scenario", ["empty", "tied", "later"])
def test_stream_control_writer_compares_only_after_freezing_every_boundary(scenario):
    msgs = {
        "empty": _raw([query(ADDRESS)])["messages"],
        "tied": _example()["messages"],
        "later": _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"],
    }[scenario]

    def capture():
        return [("private-A", _start(actor, rows)) for actor, rows, _ in _boundaries(msgs)]

    frozen = capture()
    expected = decision_drift.locate(msgs, compacted=False)
    counts = drift_stream_replay.check_first_self_reviews(frozen, expected, msgs)
    assert counts["first_review_boundaries"] == len(frozen)
    assert counts["first_review_earlier"] == int(scenario == "later")
    assert counts["first_review_with_findings"] == (0 if scenario == "empty" else len(frozen))
    if scenario == "tied":
        wrong = deepcopy(msgs)
        wrong[-3], wrong[-2] = wrong[-2], wrong[-3]
        with pytest.raises(ValueError):
            drift_stream_replay.check_first_self_reviews(capture(), expected, wrong)


def test_same_kind_pair_reordered_together_still_has_identical_public_evidence():
    msgs = _raw([query(IP, err=BAD_IP), query(IP, err=BAD_IP)])["messages"]
    actor, rows, _ = next(_boundaries(msgs))
    labels = drift_stream_replay.self_review_labels(rows, decision_drift.locate(msgs, compacted=False))
    pair = labels[1]
    assert len(pair) == 2 and pair[0]["kind"] == pair[1]["kind"]
    for sequence in (pair, pair[::-1]):
        result = _ask(actor, rows, json.dumps({"turn": 1, "issues": sequence}))
        assert result["exact_first"] and result["paired_matches"] == [1, 2]
