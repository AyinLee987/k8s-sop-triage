"""Synthetic cost cohorts with overlapping coach policies and private model-visible headers."""

import csv
import json

import pytest
from test_coach_experiment import KEY, MODE
from test_coach_experiment_v2 import V2, tagged_v2
from test_coach_grading import _record
from test_feedback_cost import _write
from test_query_arguments import _LABEL
from test_query_arguments_history import _control, _history
from test_trajectory_cost import SECRET

from scripts import trajectory_cost as cost
from triage import coach_feedback


@pytest.mark.parametrize(
    "group,mode,other", [("coach", MODE, V2), ("coach-v2", V2, MODE)]
)
def test_identical_shared_hints_and_zeros_still_belong_to_exactly_one_cost_group(
    tmp_path, group, mode, other
):
    queries = ["jq", "table"]
    extra = tagged_v2(queries) if mode == V2 else _history(queries)
    cohort = [_record("table"), extra] + [_record("clean")] * (len(cost.FILES) - 2)
    for name, raw in zip(cost.FILES, cohort, strict=True):
        _write(tmp_path / name, raw | {KEY: mode})
    report, rows = cost.analyze(tmp_path, feedback=group)
    counts = [1, 2 if mode == V2 else 0] + [0] * (len(cost.FILES) - 2)
    assert report["runs"] == len(counts) and len(rows) == len(counts) + 1
    assert report["feedback"] == {
        "mode": mode,
        "verified_hints": sum(counts),
        "runs_with_hints": sum(n > 0 for n in counts),
    }
    assert {row["feedback_mode"] for row in rows} == {mode}
    for name, count in zip(cost.FILES, counts, strict=True):
        run = report["by_run"][(tmp_path / name).stem]
        assert run["feedback"] == {
            "mode": mode,
            "verified_hints": count,
            "runs_with_hints": int(count > 0),
        }
    with pytest.raises(ValueError):
        cost.analyze(tmp_path)
    # Change only the assignment of the last zero-hint run, leaving its receipts valid.
    _write(tmp_path / cost.FILES[-1], _record("clean") | {KEY: other})
    with pytest.raises(ValueError):
        cost.analyze(tmp_path, feedback=group)


def test_v2_cli_accounts_for_the_visible_reply_and_keeps_provider_usage_separate(
    tmp_path, capsys, monkeypatch
):
    raw = tagged_v2(["jq"], [_control("jq")])
    first, second = [msg for msg in raw["messages"] if msg["role"] == "tool"]
    assert coach_feedback.marked(first) and not coach_feedback.marked(second)
    first["token_count"], second["token_count"] = 41, 13
    raw["metadata"]["tokens"]["tools_tokens"] = 54
    path = _write(tmp_path / cost.FILES[0], raw)
    original_history, seen = cost.history, []

    def capture(data):
        messages = original_history(data)
        seen.extend(m["content"] for m in messages if m["role"] == "tool")
        return messages

    monkeypatch.setattr(cost, "history", capture)
    out = tmp_path / "cost"
    assert cost.main([str(path), "--feedback", "coach-v2", "--out", str(out)]) == 0
    assert seen == [first["content"], second["content"]]
    printed = json.loads(capsys.readouterr().out)
    report = json.loads((out / "summary.json").read_bytes())
    assert (
        report["feedback"]
        == printed["feedback"]
        == {"mode": V2, "verified_hints": 1, "runs_with_hints": 1}
    )
    usage = report["usage"]
    assert usage == printed["usage"]
    assert usage["total_tokens"] == raw["total_tokens"]
    assert usage["last_total_tokens"] == raw["metadata"]["usage"]["total_tokens"]
    assert (
        usage["tool_exposure"] == 41 * 2 + 13 and usage["tool_context_mismatches"] == 0
    )
    with (out / "calls.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [(r["feedback_mode"], r["tokens_once"], r["uses"]) for r in rows] == [
        (V2, "41", "2"),
        (V2, "13", "1"),
    ]
    text = (out / "report.md").read_text(encoding="utf8")
    assert V2 in text and json.loads(path.read_bytes()) == raw
    for private in (SECRET, _LABEL, coach_feedback.KEY, "Double-quote only"):
        assert private not in text + str((printed, report, rows))


@pytest.mark.parametrize("damage", ["missing_hint", "incomplete_usage"])
def test_v2_cost_fails_closed_without_a_verified_receipt_or_complete_usage(
    tmp_path, damage
):
    raw = (
        _history(["jq"]) | {KEY: V2}
        if damage == "missing_hint"
        else tagged_v2() | {"usage_incomplete": True}
    )
    path = _write(tmp_path / cost.FILES[0], raw)
    with pytest.raises(ValueError):
        cost.analyze(path, feedback="coach-v2")
    out = tmp_path / "invalid"
    with pytest.raises(SystemExit) as exc:
        cost.main([str(path), "--feedback", "coach-v2", "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
