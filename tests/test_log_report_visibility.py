"""Counterfactual controls on the synthetic bank and a separate pair of probe worlds."""

import json
from dataclasses import replace

import pytest

from experiments.log_sample import report_cases
from experiments.log_sample import report_visibility as trial


@pytest.fixture(scope="module")
def summary():
    return trial.audit()


@pytest.fixture(scope="module")
def bank():
    return {case.key: case.raw for case in report_cases.cases()}


def test_fixed_denominator_and_separate_binary_floor(summary):
    assert [summary[k] for k in ("cases", "positive", "negative", "unsupported")] == [100, 37, 43, 20]
    # One decision per identical screen. The minority counts bound binary
    # errors even if a classifier were allowed to memorize the entire bank.
    expected = {
        "tail": (20, 11, 29, 23, 23, 7, 3),
        "previous": (28, 11, 26, 20, 20, 10, 3),
        "single": (68, 3, 6, 3, 3, 29, 3),
        "novel": (72, 0, 0, 0, 0, 31, 0),
        "guide": (76, 0, 0, 0, 0, 34, 0),
    }
    assert summary["scores"].keys() == expected.keys()
    for mode, (distinct, mixed, positive, negative, floor, revised, errors) in expected.items():
        row = summary["scores"][mode]
        assert row["ambiguity"] == {
            "distinct_inputs": distinct,
            "mixed_inputs": mixed,
            "mixed_positive": positive,
            "mixed_negative": negative,
            "minimum_binary_errors": floor,
            "guard_divergent_inputs": errors,
        }
        assert row["veto"] == {
            "removed": errors,
            "removed_false_edits": errors,
            "removed_positive": 0,
            "added": 0,
            "replaced": 0,
        }
        for reader, fp in (("visible", errors), ("guarded", 0)):
            score = row[reader]
            assert score["proposed"] == revised + fp
            assert score["valid_citations"] == score["revised"] == revised
            assert score["false_edits"] == score["invalid_citations"] == fp
            assert score["missed"] == 37 - revised
            assert score["unchanged"] == 43 - fp
            assert score["wrong_reference"] == score["unsupported_edits"] == 0


def test_probes_identical_displays_for_all_selectors_including_real_guide(summary):
    probes = summary["probes"]
    assert [probes[k] for k in ("cases", "positive", "negative", "unsupported")] == [6, 3, 3, 0]
    for row in probes["scores"].values():
        assert row["ambiguity"] == dict.fromkeys(row["ambiguity"], 3)
        assert row["visible"]["revised"] == row["guarded"]["revised"] == 3
        assert row["visible"]["false_edits"] == row["veto"]["removed_false_edits"] == 3
        assert row["guarded"]["false_edits"] == 0
    assert probes["scores"]["guide"]["extra_bytes"] == 6 * 214
    assert probes["scores"]["guide"]["extra_lines"] == 6


def test_positive_control_swap_one_equal_price_line_without_archive_access(monkeypatch):
    examples = []
    for case in trial._probes():
        view = trial._evaluate(case.raw)["guide"]
        assert view.screen.view.extra == {(1, 0)} and view.screen.view.size == 214
        first, second = view.screen.pages
        assert second.rows[0][0] == 1 and 5 not in dict(second.rows)
        text = case.raw["tool_calls"][1]["result"]["data"].splitlines()[4]
        assert len(f"[p2 l5] {text}".encode()) == 214
        new_page = replace(second, rows=((5, text), *second.rows[1:]))
        changed = replace(view.screen.view, extra=frozenset({(1, 4)}))
        examples.append((view, replace(view.screen, pages=(first, new_page), view=changed)))

    def unavailable(*args, **kwargs):
        pytest.fail("visible reader must not reopen the sources or use labels")

    monkeypatch.setattr(trial.retained_requests, "inspect", unavailable)
    monkeypatch.setattr(trial.trajectory, "parse_report", unavailable)
    monkeypatch.setattr(trial.replay, "_displays", unavailable)
    monkeypatch.setattr(report_cases, "cases", unavailable)
    for (control, left), (conflict, right) in zip(examples[::2], examples[1::2], strict=True):
        assert control.screen == conflict.screen
        assert trial._visible(control.screen) == trial._visible(conflict.screen) == control.guarded
        assert control.guarded and conflict.guarded is None
        assert trial._visible(left) == control.guarded and trial._visible(right) is None


def test_archive_calls_line_gaps_and_distinct_pages(bank):
    for key, mode, call, lines in (
        ("joined.paired_errors", "novel", 2, (4, 7)),
        ("split.http_500", "guide", 1, (7,)),
        ("alternate.paired_errors", "guide", 1, (6, 7)),
        ("straddle.paired_errors", "single", 1, (1, 31)),
    ):
        result = trial._evaluate(bank[key])[mode]
        assert result.visible == result.guarded
        assert (result.visible.call, result.visible.lines) == (call, lines)
    split = trial._evaluate(bank["split.paired_errors"])["novel"]
    assert (0, 3) in split.screen.view.extra and (1, 6) in split.screen.view.extra
    assert split.visible is split.guarded is None


def test_single_page_hides_mixed_source_conflict(bank):
    good, bad = (trial._evaluate(bank[f"mixed_{name}.http_500"]) for name in ("control", "conflict"))
    assert good["single"].screen == bad["single"].screen
    assert good["single"].visible == bad["single"].visible == good["single"].guarded
    assert bad["single"].visible and bad["single"].guarded is None
    assert bad["novel"].visible is None


@pytest.mark.parametrize("replacement", [None, trial.replay.Edit(1, (31,), "changed")])
def test_no_positive_leak_or_replaced_witness(monkeypatch, bank, replacement):
    monkeypatch.setattr(trial, "_visible", lambda screen: replacement)
    with pytest.raises(ValueError, match="invalid report visibility trial"):
        trial._evaluate(bank["visible.http_500"])


def test_cli_creates_only_aggregate_json_exclusively(summary, tmp_path, monkeypatch):
    monkeypatch.setattr(trial, "audit", lambda: summary)
    dest = tmp_path / "visibility.json"
    trial.main(["--out", str(dest)])
    text = dest.read_text(encoding="utf8")
    assert json.loads(text) == summary
    assert all(s not in text for s in ("frontend", "http.req.id", "heartbeat", "req-a", "not_causes"))
    with pytest.raises(FileExistsError):
        trial.main(["--out", str(dest)])
    assert dest.read_text(encoding="utf8") == text
