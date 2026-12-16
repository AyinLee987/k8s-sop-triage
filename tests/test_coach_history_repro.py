"""Check evidence isolation and withheld experiments with synthetic, local tool replies."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_coach_experiment import _empty_kind, _plain, tagged
from test_coach_feedback_repro import Result, _example
from test_query_visibility import PRIVATE
from test_trajectory_cost import SECRET

from scripts import coach_history_repro as replay
from triage import cart_experiment, endpoint_experiment, holmes_io, tool_evidence


def test_both_aliases_restore_the_same_views_across_parallel_query_errors():
    raw = _example()
    raw["conversation_history"] = deepcopy(raw["messages"])
    before = deepcopy(raw)
    data, stats = replay.audit(raw, Result)
    assert stats == {"messages": 3, "hints": 2, "rejected": {"duplicate": 2, "omitted": 2, "substituted": 2}}
    assert replay.compare(raw, data)["prefix_checks"] == 3
    assert raw == before and data["messages"] != raw["messages"]
    assert data["conversation_history"] == data["messages"]


def test_evidence_ignores_later_damage_and_never_counts_the_hint_itself():
    raw = tagged()
    original = _plain()["messages"]
    expected = holmes_io.evidence_history(raw)
    assert expected == original
    for i in (3, 4, 5):
        assert holmes_io.evidence_history({**raw, "messages": raw["messages"][: i + 1]}) == original[: i + 1]
    latest = raw["messages"][-2]
    latest["tool_call_id"] = raw["messages"][3]["tool_call_id"]
    current = holmes_io.evidence_history(raw)
    assert current[:6] == original[:6]
    assert current[-2]["content"] == tool_evidence._META


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_ambiguous_kind_failure_cannot_claim_a_header_or_processed_items(kind):
    data = _empty_kind(kind)
    result = data["tool_calls"][0]["result"]
    old = result["data"]
    body = json.loads(old)
    if kind == "table":
        body["header"] = "NAME"
    else:
        body["total_items_processed"] = 1
    result["data"] = json.dumps(body)
    reply = data["messages"][3]
    reply["content"] = reply["content"].replace(old, result["data"])
    with pytest.raises(ValueError):
        replay.grading_feedback.verified_assignment(data)


@pytest.mark.parametrize("part", ["images", "data"])
def test_extra_request_channels_cannot_suppress_an_expected_hint(part):
    data = _plain()
    data[replay.experiment.MODE] = replay.feedback.MODE
    for req in data["messages"][2]["tool_calls"]:
        req["function"][part] = [PRIVATE] if part == "images" else PRIVATE
    with pytest.raises(ValueError):
        replay.grading_feedback.verified_assignment(data)


@pytest.mark.parametrize("policy", [cart_experiment, endpoint_experiment])
@pytest.mark.parametrize("field", [replay.experiment.MODE, replay.experiment.COUNT])
def test_other_receipts_and_index_rows_refuse_even_a_declared_zero_from_another_policy(policy, field):
    mode = policy.feedback.MODE
    raw = {"prompt_version": "v4", policy.MODE: mode, field: 0, "tool_calls": []}
    assert policy.check(raw, mode)[0]
    with pytest.raises(SystemExit):
        policy.check_index({**raw, "tool_calls": 0, policy.COUNT: 0}, mode)


def test_report_has_only_fixed_labels_and_counts_and_does_not_overwrite(tmp_path, monkeypatch, capsys):
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(_example()), encoding="utf8")
    monkeypatch.setattr(replay.upstream, "load", lambda _: SimpleNamespace(result_type=Result))
    monkeypatch.setattr(replay.trajectory_cost, "sources", lambda _: [path])
    monkeypatch.setattr(replay.trajectory_cost, "FILES", (path.name,))
    out = tmp_path / "counts.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    assert replay.main(args) == 0
    saved = out.read_bytes()
    summary = json.loads(capsys.readouterr().out)
    assert summary == json.loads(saved)["summary"]
    assert summary["hints"] == 2 and summary["prefix_checks"] == 3
    for token in (PRIVATE, SECRET, "tool_call_id", replay.feedback.KEY, "namespace", "SYNTH_1"):
        assert token not in saved.decode()
    with pytest.raises(SystemExit):
        replay.main(args)
    assert saved == out.read_bytes()
