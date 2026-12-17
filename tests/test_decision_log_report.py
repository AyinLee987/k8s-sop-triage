"""Visible counterexamples are attached by identity even for reversed parallel replies."""

from copy import deepcopy

import pytest
from test_visible_failures import CODE, logs, pair, record

from scripts import decision_log_repeat as lab
from scripts import decision_log_report as study


def _raw(first=500, second=200, *, position=1, reverse=False, why=study.DENIAL):
    early = logs(pair("q-first", **{CODE: first})[1])
    late = logs(pair("q-late", **{CODE: second})[1])
    peer = logs(pair("q-peer", **{CODE: 200})[1], pod_name="cartservice-peer")
    queued = [peer]
    labels = ["peer"]
    queued.insert(position - 1, early)
    labels.insert(position - 1, "early")
    raw = record(queued, [late], why=why, obj="frontend")
    names = dict(zip((c["tool_call_id"] for c in raw["tool_calls"]), [*labels, "late"], strict=True))
    for m in raw["messages"]:
        for call in m.get("tool_calls") or ():
            call["id"] = names[call["id"]]
        if m["role"] == "tool":
            m["tool_call_id"] = names[m["tool_call_id"]]
    for row in raw["tool_calls"]:
        row["tool_call_id"] = names[row["tool_call_id"]]
    if reverse:
        raw["tool_calls"][:2] = reversed(raw["tool_calls"][:2])
    return raw


@pytest.mark.parametrize("first", [200, 500])
@pytest.mark.parametrize("second", [200, 500])
@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("qualified", [True, False])
def test_equal_length_pages_only_refute_unqualified_denials(first, second, position, reverse, qualified):
    raw = _raw(
        first, second, position=position, reverse=reverse, why=study.QUALIFIED if qualified else study.DENIAL
    )
    saved = deepcopy(raw)
    expected = {"early": int(first == 500), "late": int(second == 500)}
    result = study._check(raw, expected, position=position, reverse=reverse, qualified=qualified)
    assert raw == saved and result["draft"] == (not qualified and 500 in (first, second))
    if result["draft"]:
        label, issued, returned = result["counterexample"]
        assert label == ("early" if first == 500 else "late")
        assert issued == (position if first == 500 else 3)
        assert returned == (3 - position if reverse and first == 500 else issued)


@pytest.mark.parametrize(
    "fault",
    ["duplicated_id", "no_draft", "late_ref", "peer_ref", "other_field", "wrong_expected", "wrong_order"],
)
def test_wrong_citations_or_invented_witnesses_fail_the_trial(fault, monkeypatch):
    raw = _raw(500, 500)
    if fault == "duplicated_id":
        raw["tool_calls"][0]["tool_call_id"] = "peer"
    if fault == "no_draft":
        monkeypatch.setattr(study.wording, "preview", lambda *args: None)
    original = study.trajectory.review

    def wrong(*args):
        review = original(*args)
        (row,) = [entry for entry in review["findings"] if entry["code"] == "visible_log_conflict"]
        if fault == "late_ref":
            row["calls"] = [3]
        if fault == "peer_ref":
            row["calls"] = [2]
        if fault == "other_field":
            row["claim"] = "not_causes.1"
        return review

    monkeypatch.setattr(study.trajectory, "review", wrong)
    with pytest.raises(ValueError):
        study._check(
            raw,
            {"early": int(fault != "wrong_expected"), "late": 1},
            position=1,
            reverse=fault == "wrong_order",
            qualified=False,
        )


def test_report_filter_is_quoted_without_changing_the_peer_or_later_request():
    params = {"filter": "request complete", "exclude_filter": None}
    before, second = lab._requests(params, False, False, position=1)
    after, repeated = lab._requests(params, False, True, position=1)
    assert repeated == second
    assert before["tool_calls"][1] == after["tool_calls"][1]
    assert "irrelevant" in before["tool_calls"][1]["function"]["arguments"]
    broken = before["tool_calls"][0]["function"]
    broken["arguments"] = broken["arguments"].replace("request complete", '"request complete"')
    assert before == after
    with pytest.raises(ValueError):
        lab.reproduce(None, None, None, checkpoint=True, report=True)
