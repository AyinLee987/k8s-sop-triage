"""Separate archived payment coverage from a diagnosis's own numeric claims."""

from copy import deepcopy
from itertools import permutations

import pytest
from test_incident_overview import _page
from test_log_stages import record
from test_series_followup import _USER, _answer, _checkout, _payment
from test_trajectory_draft import prepare_one

from triage import incident_payment, trajectory


def sample(*pages, **changes):
    pages = pages or (_payment(), _checkout())
    raw = record(*pages)
    raw["messages"].insert(0, dict(_USER))
    raw["messages"][-1] = _answer(**changes)
    raw["result"] = raw["messages"][-1]["content"]
    for call, (_, text) in zip(raw["tool_calls"], pages, strict=True):
        call["result"].update(status="success", data=text)
    return raw


def _check(raw):
    return incident_payment.inspect(raw, trajectory.review(raw))


@pytest.mark.parametrize("archive", tuple(permutations(range(3))))
@pytest.mark.parametrize("reply", tuple(permutations(range(3))))
def test_issued_returned_and_archived_indices_are_independent(archive, reply):
    raw = sample(_payment(), _payment(limit=40), _checkout())
    messages = raw["messages"]
    one = messages[1]
    one["tool_calls"] += messages[3]["tool_calls"] + messages[5]["tool_calls"]
    raw["messages"] = [messages[0], one, *(messages[2 * i + 2] for i in reply), messages[-1]]
    raw["tool_calls"] = [raw["tool_calls"][i] for i in archive]
    before = deepcopy(raw)
    note = _check(raw)
    assert note["turn"] == 2
    w = note["window"]
    assert w["anchor"]["issued"] == 3 and w["template"]["issued"] == 1
    assert len(w["payments"]) == 2
    for ref in (w["template"], w["anchor"], *w["payments"]):
        i = ref["issued"] - 1
        assert ref["call"] == archive.index(i) + 1
        assert ref["returned"] == reply.index(i) + 1
        assert ref["visible_from"] == 2
    assert raw == before


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("damage", ["body", "params", "failure", "no_data", "return_code", "outer_status"])
def test_disputed_page_blocks_time_suggestion_but_not_arithmetic(index, damage):
    raw = sample()
    tool = raw["tool_calls"][index]
    result = tool["result"]
    if damage == "body":
        result["data"] = "private"
    elif damage == "params":
        result["params"]["limit"] += 1
    elif damage == "return_code":
        result["return_code"] = 1
    elif damage == "outer_status":
        tool["status"] = "error"
    else:
        result["status"] = "error" if damage == "failure" else damage
    note = _check(raw)
    assert note and note["window"] is None and note["interval"]["median_ms"] == 173


@pytest.mark.parametrize(
    "key,value",
    [
        ("num_compactions", 1),
        ("num_compactions", False),
        ("record_only", True),
        ("log_feedback_mode", None),
        ("result", "unlinked"),
        ("error", "failed"),
    ],
)
def test_unverified_record_cannot_supply_a_final_claim(key, value):
    assert _check({**sample(), key: value}) is None


def test_signed_or_ambiguous_transcript_is_not_used():
    raw = sample()
    raw["messages"][-1]["thought_signature"] = "private"
    assert _check(raw) is None
    raw = sample()
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][2]["content"] += "extra"
    assert _check(raw) is None


def test_application_mechanism_can_still_need_payment_logs():
    note = _check(sample(mechanism="app"))
    assert note["window"] and note["interval"] is None
    assert "网络原因" not in incident_payment.markdown(note)


def test_aligned_windows_still_require_independent_network_evidence():
    note = _check(sample(_payment(end_time="2027-02-03T03:06:00Z"), _checkout()))
    assert note["window"] is None and note["interval"]
    assert "保留 80 行" not in incident_payment.markdown(note)


@pytest.mark.parametrize("chat", [True, False])
def test_single_report_links_evidence_but_omits_all_query_material(tmp_path, chat):
    raw = sample()
    if chat:
        raw["analysis"] = raw.pop("result")
        raw["conversation_history"] = raw.pop("messages")
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert all(
        x in text
        for x in (
            "240 秒",
            "提前 60 秒",
            "归档 #1",
            "归档 #2",
            "80 行",
            "2 行未展示",
            "尚未补查",
            "网络原因",
            "173 毫秒",
        )
    )
    assert all(
        x not in text
        for x in ("private", "2027-", "03:06", "pod_name", "PlaceOrder|payment", "user_id", "paymentservice")
    )


def test_separate_failed_query_metadata_does_not_suppress_a_verified_window():
    raw = sample(_payment(pod_name="frontend-private-pod"), _payment(), _checkout())
    raw["tool_calls"][0]["result"]["status"] = "error"
    trace = trajectory.review(raw)
    assert "follow_up" in trace["events"][0]
    note = incident_payment.inspect(raw, trace)
    assert note["window"]["anchor"]["call"] == 3
    assert note["window"]["template"]["call"] == 2
    trace["events"][1]["turn"] = True
    assert not incident_payment.inspect(raw, trace)["window"]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    "damage",
    [
        "call_id",
        "name",
        "tool_name",
        "role",
        "missing_params",
        "missing_data",
        "outer_params",
        "second_result",
        "extra_data",
        "images",
        "arguments",
        "signature",
    ],
)
def test_receipt_body_and_identity_required_for_both_log_targets(index, damage):
    raw = sample()
    call = raw["tool_calls"][index]
    result = call["result"]
    if damage == "call_id":
        result["tool_call_id"] = raw["tool_calls"][1 - index]["tool_call_id"]
    elif damage in ("name", "tool_name"):
        result[damage] = "other"
    elif damage == "role":
        result["role"] = "assistant"
    elif damage == "missing_params":
        result.pop("params")
    elif damage == "missing_data":
        result.pop("data")
    elif damage == "outer_params":
        call["params"] = {}
    elif damage == "second_result":
        result["result"] = {}
    elif damage == "extra_data":
        call["data"] = "private"
    elif damage == "images":
        result["images"] = ["private"]
    elif damage == "arguments":
        result["arguments"] = "{}"
    else:
        result["tool_coach_hint"] = "private"
    note = _check(raw)
    assert note["window"] is None and note["interval"]["median_ms"] == 173
    assert "支付查询" not in incident_payment.markdown(note)


@pytest.mark.parametrize("value", [False, True, 0, 1, 2, 4, 3.0, None, "3", []])
def test_declared_model_call_counter_must_match_complete_turns(value):
    raw = sample()
    raw["num_llm_calls"] = value
    assert _check(raw) is None
    raw["num_llm_calls"] = 3
    assert _check(raw)["window"]


def test_even_a_non_template_payment_receipt_can_invalidate_the_window():
    raw = sample(_payment(), _payment(limit=40), _checkout())
    assert _check(raw)["window"]["template"]["call"] == 1
    raw["tool_calls"][1]["result"].pop("data")
    assert _check(raw)["window"] is None
