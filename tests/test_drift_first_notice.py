"""Only the first locally available observation may request attention."""

import json
from copy import deepcopy

import pytest
from test_drift_first_verified import _example
from test_endpoint_query import BAD_IP, IP, query
from test_query_comparison import DENIED, entry
from test_tool_localization_query import _raw

from scripts import drift_notice_replay
from triage import decision_drift, drift_first_notice


def _review(messages):
    before = deepcopy(messages)
    result = drift_first_notice.review(messages, compacted=False)
    assert messages == before
    assert not any(
        s in json.dumps(result)
        for s in ("Cannot index", "edge-a", "ip-address", "request-a", "service-name", "private", "boutique")
    )
    return result


def test_later_reply_does_not_overwrite_the_first_draft_even_with_an_earlier_sibling():
    h = _example()["messages"]
    first = {"state": "first", "phase": "draft", "turn": 1, "items": [{"issued": 2, "kind": "metadata_path"}]}
    assert _review(h[:2]) == first
    assert _review(h[:3]) == {"state": "unverified"}
    assert _review(h[:4]) == _review(h) == {**first, "state": "prior"}
    assert drift_notice_replay.replay(h)[1].issued == {2}
    assert len(decision_drift.first_verified(decision_drift.locate(h, compacted=False))) == 2


def test_earlier_reply_before_next_draft_needs_no_fictitious_assistant_choice():
    h = _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"]
    assert _review(h[:3]) == {"state": "quiet"}
    first = {"state": "first", "turn": 1, "phase": "reply", "items": [{"issued": 1, "kind": "jq_index"}]}
    assert _review(h[:4]) == first
    for stop in (5, 6, 7):
        assert _review(h[:stop]) == {**first, "state": "prior"}
    assert drift_notice_replay.replay(h)[1].phase == "reply"


@pytest.mark.parametrize("tied", [True, False])
def test_reversed_response_order_uses_issued_numbers_and_all_concurrent_receipts(tied):
    h = _raw([query(IP, err=BAD_IP) if tied else query(IP), query(IP, err=BAD_IP)])["messages"]
    seen = _review(h[:-1])
    assert seen["state"] == "first" and [i["issued"] for i in seen["items"]] == ([1, 2] if tied else [2])
    h[3], h[4] = h[4], h[3]
    assert _review(h[:-1]) == seen
    assert drift_notice_replay.replay(h)[1].issued == ({1, 2} if tied else {2})


def test_permission_denial_stays_out_of_this_channel_and_cannot_preempt_a_later_problem():
    h = _raw([entry(error=DENIED)], [query(IP, err=BAD_IP)])["messages"]
    assert _review(h[:4]) == {"state": "quiet"}
    assert _review(h[:-1]) == {
        "state": "first",
        "phase": "reply",
        "turn": 2,
        "items": [{"issued": 2, "kind": "jq_index"}],
    }
    assert drift_notice_replay.replay(h)[1].turn == 2


@pytest.mark.parametrize(
    "damage", ["id", "name", "ambiguous", "mixed_user", "omitted", "duplicate", "arguments", "clock"]
)
def test_unverified_boundaries_fail_closed(damage):
    h = _raw([query(IP, err=BAD_IP), query(IP)])["messages"][:-1]
    if damage == "id":
        h[-1]["tool_call_id"] = "private"
    elif damage == "name":
        h[-1]["name"] = "private"
    elif damage == "ambiguous":
        h[-1]["result"] = "private"
    elif damage == "mixed_user":
        h.insert(2, {"role": "user", "content": "private"})
    elif damage == "omitted":
        h[-1]["content"] = decision_drift._OMITTED_LOG
    elif damage == "duplicate":
        h[-1] = deepcopy(h[-2])
    elif damage == "arguments":
        h[-1]["arguments"] = "private"
    else:
        h[-1]["token_count"] = False
    assert _review(h) == {"state": "unverified"}
    assert drift_notice_replay.replay(h) == ("unverified", None)


@pytest.mark.parametrize("flag", [None, 0, True, "false"])
def test_explicit_original_messages_required(flag):
    assert drift_first_notice.review(_example()["messages"], compacted=flag) == {"state": "unverified"}


def test_raw_diagnostic_words_or_malformed_body_are_not_a_supported_tool_card():
    h = _raw([query(IP, err=BAD_IP)])["messages"]
    h[-2]["content"] = BAD_IP
    assert _review(h)["state"] != "first" and _review(h[:-1])["state"] != "first"


def test_every_emission_is_locked_before_the_next_choice_or_later_answer():
    h = _example()["messages"]
    assert drift_notice_replay.check_boundaries(h) == {
        "draft": 1,
        "reply": 1,
        "answer": 1,
        "first": 1,
        "prior": 2,
    }
    h = _raw([query(IP, err=BAD_IP)], [query(IP, err=BAD_IP)])["messages"]
    assert drift_notice_replay.check_boundaries(h) == {
        "draft": 2,
        "reply": 2,
        "answer": 1,
        "quiet": 1,
        "first": 1,
        "prior": 3,
    }


def test_replay_compares_only_after_the_initial_candidate_is_frozen(monkeypatch):
    # This test must not rely on, or open, any historical archive.
    from scripts import redecision

    monkeypatch.setattr(redecision, "histories", lambda: (_ for _ in ()).throw(AssertionError("archive")))
    h = _raw([query(IP, err=BAD_IP)])["messages"]
    assert drift_notice_replay.replay(h)[1].issued == {1}
    assert drift_notice_replay.check_boundaries(h)["first"] == 1
    h[3]["name"] = "other"
    with pytest.raises(ValueError, match="unverified"):
        drift_notice_replay.check_boundaries(h)


def test_replay_refuses_an_assistant_choice_between_responses_and_a_prior_notice_cannot_escape():
    h = _example()["messages"]
    h.insert(3, {"role": "assistant", "content": "private"})
    assert _review(h) == {"state": "unverified"}
    assert _review(h[:4]) == {"state": "unverified"}
