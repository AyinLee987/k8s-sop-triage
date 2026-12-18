"""Evidence removal on synthetic visible conversations, without a new model answer."""

import json
from copy import deepcopy

import pytest
from test_decision_scope import _card, _page, _scenario
from test_decision_series import EXACT, PRIVATE, VALUES, _pending, root
from test_tool_followup_log import example

from scripts import drift_answer_evidence as audit
from triage import decision_drift


def _rows(card=True, *pages):
    history, body = _scenario(card, *pages)
    return [*history, {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}]


def _measure(messages):
    copy = deepcopy(messages)
    (event,) = decision_drift.pending(messages, compacted=False)["events"]
    data = audit.experiment(messages, event)
    assert copy == messages
    raw = json.dumps(data, ensure_ascii=False)
    for marker in (
        "private",
        PRIVATE,
        "visa_electron",
        "frontend",
        "payment",
        "rpc error",
        "tool_call_id",
        VALUES,
    ):
        assert marker not in raw
    return data


@pytest.mark.parametrize("card", [True, False])
def test_initial_input_and_cited_page_must_both_be_present(card):
    rows = _rows(card)
    result = _measure(rows)
    assert result["turn"] == 2
    assert result["same_source_turns"] == [2] and not result["other_source_turns"]
    assert result["changes"] == [{"issued": 1, "state": "absent"}]
    assert result["only_cited_tool_text"] == "same"
    assert all(
        result[k] == "absent" for k in ("no_tool_text", "no_prompt_text", "answer_alone", "prompt_and_answer")
    )
    assert decision_drift.pending(rows, compacted=True) is None
    # A structurally valid monitor for the other case, with the same complaint.
    rows[0] = _rows(not card)[0]
    assert decision_drift.pending(rows, compacted=False)["events"] == []


def test_a_late_pair_cannot_explain_an_earlier_completion_until_the_pair_is_visible():
    error, done = _card()
    rows = _rows(True, _page(done), _page(error), _page(error, done))
    result = _measure(rows)
    assert result["same_source_turns"] == [4] and not result["other_source_turns"]
    assert result["changes"] == [{"issued": 3, "state": "absent"}]
    assert result["single_masks"] == {"same": 2, "absent": 1}
    assert result["only_cited_tool_text"] == "same"


def test_repeated_witness_is_a_source_change_and_not_a_lost_check():
    page = _page(*_card())
    result = _measure(_rows(True, page, page))
    assert result["same_source_turns"] == [2, 3] and result["turn"] == 3
    assert result["changes"] == [{"issued": 1, "state": "changed"}]
    assert result["single_masks"] == {"same": 1, "changed": 1}


def test_same_round_reversal_tracks_issued_id_even_when_cited_page_returns_first():
    err, done = _card()
    rows = _rows(True, _page(done), _page(err, done))
    rows[1]["tool_calls"] += rows.pop(3)["tool_calls"]
    rows[2], rows[3] = rows[3], rows[2]
    result = _measure(rows)
    assert result["same_source_turns"] == [2]
    assert result["changes"] == [{"issued": 2, "state": "absent"}]
    assert result["only_cited_tool_text"] == "same"


def test_report_arithmetic_stands_alone_and_integer_tokens_are_capped_per_value_per_message():
    rows = example()["messages"][:-1] + [_pending(root(explains=EXACT))]
    for m in rows[:-1]:
        if m["role"] == "tool":
            m["content"] = "138 138 138 1138"
        elif m["role"] == "assistant":
            m["content"] = "144 157 1157"
    result = _measure(rows)
    assert result["public_text_before"] == [1, 2]
    assert result["literal_tokens"] == {"listed": 7, "tool_max": 1, "assistant_max": 2}
    assert result["single_masks"] == {"same": 2}
    assert result["changes"] == []
    assert result["only_cited_tool_text"] is None
    assert all(
        result[k] == "same" for k in ("no_tool_text", "no_prompt_text", "answer_alone", "prompt_and_answer")
    )


def test_invalid_boundary_is_distinct_from_absence_and_wrong_turn():
    step = decision_drift.pending(_rows(), compacted=False)
    (target,) = step["events"]
    assert audit._find(None, target) == "invalid"
    assert audit._find({"events": []}, target) == "absent"
    assert audit._find(step, {**target, "turn": 1}) == "changed"
    with pytest.raises(ValueError):
        audit.experiment(_rows(), {**target, "turn": 1})
