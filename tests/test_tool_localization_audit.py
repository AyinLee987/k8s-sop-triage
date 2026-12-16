"""Only temporary synthetic investigations and labels. Never use judgments in the detector."""

import json

import pytest
from test_log_arguments import SECRET, trace
from test_tool_localization_log import _combined
from test_tool_localization_query import _raw, _table

from scripts import review_audit, trajectory_cost
from scripts import tool_localization_audit as audit


def _events(turn, calls):
    return [{"call": c, "turn": turn} for c in calls]


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ([], [], "neither"),
        ([2], [], "previous_only"),
        ([], [1], "evidence_only"),
        ([1, 2], [2], "overlap"),
        ([5, 6], [1, 2], "same_turn_disjoint"),
        ([1, 1, 3], [3, 1], "same_calls"),
    ],
)
def test_order_within_a_turn_never_breaks_ties(old, new, expected):
    assert audit._relation(_events(1, old), _events(1, new)) == expected


@pytest.fixture
def cohort(tmp_path, monkeypatch):
    names = trajectory_cost.FILES[:4]
    rows = [trace(later=[]), _raw([_table()]), _combined(), {**trace(), "num_compactions": 1}]
    monkeypatch.setattr(trajectory_cost, "DEFAULT", tmp_path)
    monkeypatch.setattr(trajectory_cost, "FILES", names)
    for name, raw in zip(names, rows, strict=True):
        (tmp_path / name).write_text(json.dumps(raw), encoding="utf8")
    received = []
    original = audit.tool_localization.locate

    def locate(raw):
        received.append(True)
        assert "pass" not in raw and "passed" not in raw
        return original(raw)

    def labels(*_):
        assert len(received) == len(names)
        return {name: {"passed": i % 2 == 0} for i, name in enumerate(names)}

    for name in ("grades_final.json", "blind_key.json"):
        (tmp_path / name).write_text('{"runs":[]}', encoding="utf8")
    monkeypatch.setattr(audit.tool_localization, "locate", locate)
    monkeypatch.setattr(review_audit, "GRADES", tmp_path)
    monkeypatch.setattr(review_audit, "match", labels)
    return tmp_path, received


def test_grade_join_is_optional_and_always_after_last_candidate(cohort, monkeypatch):
    folder, received = cohort
    with monkeypatch.context() as m:
        m.setattr(review_audit, "GRADES", folder / "absent")
        blind = audit.audit()
    assert "frozen_verdicts" not in blind["summary"]
    received.clear()
    report = audit.audit(with_grades=True)
    frozen = report["summary"].pop("frozen_verdicts")
    assert blind == report and SECRET not in json.dumps(report)
    assert frozen["both"] == {"passed": 2, "failed": 0}
    assert frozen["evidence_only"] == {"passed": 0, "failed": 1}
    assert frozen["abstain"] == {"passed": 0, "failed": 1}
    assert report["summary"]["relations"] == {"abstain": 1, "same_calls": 1, "earlier": 1, "evidence_only": 1}


def test_refuse_partial_labels_without_creating_a_report(cohort, monkeypatch, capsys):
    folder, _ = cohort
    monkeypatch.setattr(review_audit, "match", lambda *_: {SECRET: {"passed": True}})
    path = folder / "report.json"
    with pytest.raises(SystemExit) as exc:
        audit.main(["--out", str(path), "--with-grades"])
    streams = capsys.readouterr()
    assert exc.value.code == 2 and not path.exists() and not streams.out and SECRET not in streams.err


def test_unlabeled_output_is_repeatable_and_does_not_overwrite_existing_reports(cohort):
    folder, _ = cohort
    path = folder / "report.json"
    assert audit.main(["--out", str(path)]) == 0
    before = path.read_bytes()
    with pytest.raises(SystemExit):
        audit.main(["--out", str(path)])
    assert before == path.read_bytes() and json.loads(before) == audit.audit()


def test_legacy_baseline_comparison_refuses_other_experiments():
    with pytest.raises(ValueError):
        audit._candidate({**trace(), "log_feedback_mode": "argument-hint-v1"})


@pytest.mark.parametrize("with_grades", [True, False])
def test_supplement_has_its_own_denominator_and_never_changes_the_main_report(cohort, with_grades, capsys):
    folder, received = cohort
    first, second, *_ = trajectory_cost.FILES
    for name, text in (
        (first, '{"root_causes":['),
        (second, '```json\n{"root_causes":[]}\n```\nprivate-suffix'),
    ):
        path = folder / name
        raw = json.loads(path.read_bytes())
        raw["messages"][-1]["content"] = raw["result"] = text
        path.write_text(json.dumps(raw), encoding="utf8")
    original = audit.audit(with_grades=with_grades)
    assert "tool_only" not in original
    received.clear()
    out = folder / "new.json"
    args = ["--out", str(out), "--tool-only"]
    if with_grades:
        args.append("--with-grades")
    assert audit.main(args) == 0
    result = json.loads(out.read_bytes())
    extra = result.pop("tool_only")
    assert original == result and result["summary"]["states"] == {"ready": 1, "abstain": 3}
    rows = extra.pop("checks")
    assert [r["state"] for r in rows] == ["tool_only", "tool_only"]
    assert [r["first"][0]["code"] for r in rows] == ["log_unquoted", "columns"]
    assert "private-suffix" not in json.dumps(rows) and SECRET not in json.dumps(rows)
    assert extra == {
        "abstained": 3,
        "checked": 2,
        "unavailable": 1,
        "with_candidates": 2,
        "calls": 2,
        "reasons": {"malformed_report": 1, "nonfinal_report": 1},
        "withheld": {},
    }
    assert json.loads(capsys.readouterr().out) == {**result["summary"], "tool_only": extra}


def test_default_never_attempts_rechecking_abstained_reports(cohort, monkeypatch):
    monkeypatch.setattr(audit.tool_localization, "supplement", lambda raw: pytest.fail("unexpected supplement"))
    assert "tool_only" not in audit.audit()


def test_ordinary_abstention_without_eligible_history_produces_an_empty_supplement(cohort):
    report = audit.audit(tool_only=True)
    extra = report["tool_only"]
    assert (extra["checked"], extra["abstained"], extra["unavailable"]) == (0, 1, 1)
    assert extra["checks"] == [] and extra["withheld"] == extra["reasons"] == {}
