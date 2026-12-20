"""A local pointer requires the whole first batch and its corresponding receipts."""

import json
from copy import deepcopy

import pytest
from test_coach_experiment import tagged
from test_decision_log_time import _time
from test_drift_metadata_rows import _origin
from test_endpoint_query import BAD_IP, IP, query
from test_log_end_time import _ERROR
from test_tool_localization_query import _raw

from scripts import incident_drift as subject
from scripts import incident_drift_audit as audit
from scripts import review_queue
from triage import drift_prompt


def mixed():
    return _raw([query(IP, err=BAD_IP), _origin()])


def _time_record():
    raw = _raw([_time()])
    raw["tool_calls"][0]["result"].update(error=_ERROR, data="")
    return raw


def _screen(raw):
    before = deepcopy(raw)
    entry = review_queue.local_entry(raw)
    result = subject.first_tools(raw, entry)
    assert raw == before
    return result


def test_tied_draft_and_reply_have_distinct_times_and_correct_archives():
    raw = mixed()
    raw["tool_calls"].reverse()
    a, b = _screen(raw)
    assert (a["turn"], a["issued"], a["archive"], a["verified_from"], a["verified_by"]) == (
        1,
        1,
        2,
        2,
        "reply",
    )
    assert (b["turn"], b["issued"], b["archive"], b["verified_from"], b["verified_by"]) == (
        1,
        2,
        1,
        1,
        "draft",
    )
    assert a["kind"] == "address_index" and b["kind"] == "metadata_path"
    assert "第 3 列" in b["note"]
    text = json.dumps([a, b], ensure_ascii=False)
    assert not any(
        s in text for s in ("private-", "tool_call_id", "deployment.kubernetes.io", "Cannot index")
    )
    counts = audit.compare(review_queue.local_entry(raw), [a, b])
    assert counts["case_more_ties"] == counts["old_first_overlap"] == counts["new_to_hints"] == 1


@pytest.mark.parametrize(
    "make,expected",
    [
        (lambda: _raw([_origin()]), "new_only"),
        (lambda: _raw([_origin()], [query(IP, err=BAD_IP)]), "earlier"),
        (lambda: _raw([query(IP, err=BAD_IP)]), "same"),
        (_time_record, "new_only"),
    ],
)
def test_align_older_tool_hints_by_original_request(make, expected):
    raw = make()
    raw["tool_calls"].reverse()
    result = _screen(raw)
    counts = audit.compare(review_queue.local_entry(raw), result)
    assert counts["case_" + expected] == 1
    if expected == "earlier":
        assert counts["turns_earlier_1"] == 1


@pytest.mark.parametrize("slot", [0, 1])
@pytest.mark.parametrize("damage", ["competing", "params", "data", "id", "missing"])
def test_one_unbound_sibling_withholds_the_group_instead_of_promoting_later(slot, damage):
    raw = _raw([query(IP, err=BAD_IP), _origin()], [_origin()])
    call = raw["tool_calls"][slot]
    if damage == "competing":
        call["result"]["content"] = "other"
    elif damage == "missing":
        raw["tool_calls"].pop(slot)
    elif damage == "id":
        call["tool_call_id"] = "other"
    elif damage == "params":
        call["result"]["params"]["namespace"] = "other"
    else:
        call["result"]["data"] += "changed"
    assert _screen(raw) is None


@pytest.mark.parametrize("end", ["call", "result"])
def test_second_channel_on_archived_log_suppresses_the_pointer(end):
    raw = _time_record()
    item = raw["tool_calls"][0]
    (item if end == "call" else item["result"])["content"] = "conflicting"
    assert _screen(raw) is None


@pytest.mark.parametrize(
    "patch",
    [
        {"num_llm_calls": False},
        {"num_compactions": 1},
        {"finish_reason": "length"},
        {"prompt_version": "v3"},
        {"prompt_version": None},
        {"record_only": True},
        {"metadata": {"coach_hint_count": 1}},
    ],
)
def test_unsupported_incident_never_gains_a_verified_pointer(patch):
    raw = _raw([_origin()])
    raw.update(patch)
    assert _screen(raw) is None


def test_changed_or_annotated_history_is_not_an_original():
    assert _screen(tagged()) is None
    raw = _raw([_origin()])
    raw["messages"][3]["content"] += drift_prompt._COUNT_GUIDE
    assert _screen(raw) is None
    raw = _raw([_origin()])
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][3]["content"] += "different"
    assert _screen(raw) is None


def test_bad_prior_receipt_is_checked_even_if_not_displayed():
    raw = _raw([_origin()], [_origin()])
    raw["tool_calls"][0]["result"]["content"] = "other"
    with pytest.raises(ValueError):
        subject._bind(raw["messages"], raw["tool_calls"], [{"issued": 2, "prior": [1]}])
