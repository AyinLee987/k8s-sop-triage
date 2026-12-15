"""Both JSON spellings identify one investigation. All data here are synthetic."""

import json
from copy import deepcopy

import pytest
from test_holmes_io import simulate
from test_route_sample_proof import case
from test_terminal_history import ANSWER, sample
from test_trajectory_cost import fixture, result

from scripts import (
    history_conflicts_repro,
    log_preview_eval,
    log_table_eval,
    make_grading_packet,
    trajectory_cost,
)
from triage import holmes_io, route_prompt, sample_match, symptom_scope, trajectory


def counted_record():
    raw = fixture([result(name="fetch_skill")])
    raw["result"] = raw["messages"][-1]["content"] = ANSWER
    raw["messages"][2]["tool_calls"][0]["function"]["arguments"] = "{}"
    return raw


@pytest.mark.parametrize("alias", ["messages", "conversation_history"])
@pytest.mark.parametrize("bad", [[], None, False, "", {}, 0])
@pytest.mark.parametrize("chat", [True, False])
def test_empty_history_is_only_an_omission_for_chat(alias, bad, chat):
    raw = counted_record()
    raw["conversation_history"] = raw["messages"]
    raw[alias] = bad
    if chat:
        raw["analysis"] = raw.pop("result")
    issue = holmes_io.terminal_problem(raw, ANSWER, chat=chat)
    if chat and (bad is None or bad == []):
        assert issue is None and holmes_io.history(raw)
        assert trajectory.normalize(raw)[2]
        assert trajectory_cost.audit(raw)[0]["tool_exposure"] == 10
    else:
        assert issue == "invalid_history" and holmes_io.history(raw) is None
        assert trajectory.normalize(raw) == (0, [], False)
        assert trajectory.review(raw)["state"] == "abstain"
        with pytest.raises(ValueError, match="history"):
            trajectory_cost.audit(raw)


@pytest.mark.parametrize(
    "a,b",
    [
        ({"a": False}, {"a": 0}),
        ({"b": 1.0}, {"b": 1}),
        ({"c": 1}, {"c": True}),
        (["one", "two"], ["two", "one"]),
        ({"a": None}, {}),
        (" 诊断", "诊断"),
        (float("inf"), float("inf")),
        ("\ud800", "\ud800"),
        ({"\ud800": "same"}, {"\ud800": "same"}),
        (0.0, -0.0),
    ],
)
def test_nested_tool_arguments_are_type_and_order_sensitive(a, b):
    raw = sample()
    raw["conversation_history"] = deepcopy(raw["messages"])
    for alias, value in (("messages", a), ("conversation_history", b)):
        raw[alias][0]["tool_calls"][0]["function"]["arguments"] = value
    assert holmes_io.history_conflict(raw)
    assert not holmes_io.history(raw)
    assert holmes_io.problem(raw) == "invalid_history"


def test_conflicting_tool_reply_is_neither_published_nor_sent_for_grading(tmp_path, monkeypatch):
    raw = counted_record()
    raw["conversation_history"] = deepcopy(raw["messages"])
    raw["conversation_history"][3]["content"] = "DIFFERENT"
    simulated = []
    payload = json.dumps(raw)
    simulate(monkeypatch, payload, 0, simulated)
    path = tmp_path / "out.json"
    failed = holmes_io.run_cli(["holmes"], {}, path)
    assert len(simulated) == 1 and not path.exists()
    assert failed == {
        **holmes_io.usage(raw),
        "error": "invalid_history",
        "usage_incomplete": True,
        "exit": 0,
        "wall_s": failed["wall_s"],
    }
    assert failed["total_tokens"] == 122
    path.write_text(payload, encoding="utf8")
    with pytest.raises(ValueError):
        make_grading_packet._answer(path)


@pytest.mark.parametrize("table", ["legacy", "shown"])
@pytest.mark.parametrize("alias", ["messages", "conversation_history"])
def test_disagreement_in_tool_text_cannot_select_a_sample_or_route_count(table, alias):
    raw, poll = case(False, table=table)
    raw["conversation_history"] = deepcopy(raw["messages"])
    assert sample_match.diagnose(raw, poll)["matched"] == 2
    tool = next(m for m in raw[alias] if m["role"] == "tool")
    tool["content"] = "redacted"
    view = sample_match.diagnose(raw, poll)
    assert view["reason"] == "trace" and "matrix" not in view and "matched" not in view
    assert symptom_scope.monitor(raw) is None
    assert not route_prompt.valid_record(raw)
    assert not route_prompt.exposed(raw, raw["before"])


def test_log_evaluations_follow_the_same_alias_and_reject_duplicate_keys(tmp_path):
    file = tmp_path / trajectory_cost.FILES[0]
    raw = fixture([result()])
    file.write_text(json.dumps(raw), encoding="utf8")

    def read():
        return log_preview_eval.evaluate(file, [4096]), log_table_eval.evaluate(file)

    expected = read()
    raw["conversation_history"] = raw.pop("messages")
    file.write_text(json.dumps(raw), encoding="utf8")
    assert read() == expected
    raw["messages"] = deepcopy(raw["conversation_history"])
    file.write_text(json.dumps(raw), encoding="utf8")
    assert read() == expected
    raw["messages"][3]["content"] = "redacted"
    for text in (json.dumps(raw), '{"messages":null,' + json.dumps(raw)[1:]):
        file.write_text(text, encoding="utf8")
        with pytest.raises(ValueError):
            log_preview_eval.evaluate(file, [4096])
        with pytest.raises(ValueError):
            log_table_eval.evaluate(file)


def test_reproduction_exports_counts_only_and_does_not_mutate_source():
    raw = counted_record()
    before = deepcopy(raw)
    assert history_conflicts_repro.check(raw) == {
        "runs": 1,
        "calls": 1,
        "turns": 2,
        "original_drafts": 0,
        "renamed_unchanged": 1,
        "two_matching_unchanged": 1,
        "tool_text_conflicts_blocked": 2,
        "tool_count_conflicts_blocked": 2,
        "usage_preserved_on_conflict": 4,
    }
    assert raw == before
