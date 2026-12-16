"""Synthetic paired review, using separate independent turn and call judgments."""

import json

import pytest
from test_query_comparison import entry
from test_query_visibility import PRIVATE
from test_review_pairs import save
from test_tool_localization_log import _combined
from test_tool_localization_query import _raw, _table
from test_trajectory_cost import SECRET
from test_trajectory_review import ARGS, log_trace

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage.holmes_io import read_response


def _batch(root, raw):
    src, batch = root / "src", root / "batch"
    src.mkdir()
    save(src / "FL01-r1.json", raw)
    review.prepare(src, batch)
    (ticket,) = read_response(batch / "local/index.json")
    return src, batch, ticket


@pytest.fixture
def parallel(tmp_path):
    good = entry("table", expr=".metadata.name", rows=1)
    return _batch(tmp_path, _raw([_table(), _table(), good], [_table()]))


def _labels(sheet, ticket, label):
    data = read_response(sheet / "first-errors.json")
    data["first_errors"][ticket] = label
    path = sheet.parent / "labels.json"
    save(path, data)
    return path


def _score(sheet, ticket, label):
    out = sheet.parent / "scored"
    pairs.score(sheet, sheet / "grades.json", out, first_errors=_labels(sheet, ticket, label))
    return read_response(out / "localization.json"), read_response(out / "tool-localization.json")


@pytest.mark.parametrize("enabled", [False, True])
def test_evidence_never_changes_the_three_blind_sheet_schemas(parallel, tmp_path, enabled):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    args = ["prepare", str(batch), "--source", str(src), "--out", str(sheet)]
    assert pairs.main(args + (["--tool-evidence"] if enabled else [])) == 0
    key = read_response(sheet / "private.json")
    assert key["version"] == (2 if enabled else 1)
    row = key["runs"][ticket]
    if enabled:
        assert row["call_turns"] == [1, 1, 1, 2]
        evidence = row["tool_evidence"]
        assert set(evidence) == {"state", "first", "first_visible"}
        assert evidence["state"] == "ready"
        assert {v["call"] for v in evidence["first"]} == {1, 2}
    else:
        assert "tool_evidence" not in row and "call_turns" not in row

    reports, grades, errors = [
        read_response(sheet / name) for name in ("reports.json", "grades.json", "first-errors.json")
    ]
    assert set(reports) == {"batch", "answers"}
    assert set(grades) == {"batch", "grades"}
    assert set(errors) == {"batch", "first_errors"}
    assert reports["batch"] == grades["batch"] == errors["batch"]
    assert errors["first_errors"] == {ticket: None}
    assert reports["answers"] and grades["grades"] == dict.fromkeys(reports["answers"])
    assert ticket not in json.dumps([reports, grades])
    public = json.dumps([reports, grades, errors])
    for token in ("FL01", "suspects", "call_turns", "tool_evidence", "first_visible", "columns", '"calls"'):
        assert token not in public
    for token in (PRIVATE, SECRET, ".spec.containers", "invalid array index"):
        assert token not in public and token not in json.dumps(key)


def test_evidence_requires_original_records_before_writing_any_sheet(parallel, tmp_path):
    _, batch, _ = parallel
    sheet = tmp_path / "blind"
    with pytest.raises(ValueError):
        pairs.prepare(batch, sheet, tool_evidence=True)
    assert not sheet.exists()
    with pytest.raises(SystemExit) as exc:
        pairs.main(["prepare", str(batch), "--tool-evidence", "--out", str(sheet)])
    assert exc.value.code == 2
    assert not sheet.exists()


def test_original_sheet_keeps_turn_only_scoring_and_rejects_call_labels(parallel, tmp_path):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src)
    label = {"kind": "tool", "turns": [1, 1]}
    out = tmp_path / "scored"
    pairs.score(sheet, sheet / "grades.json", out, first_errors=_labels(sheet, ticket, label))
    baseline = read_response(out / "localization.json")
    assert "call_metrics" not in baseline
    assert not {"call_overlap", "call_exact"} & baseline["runs"][ticket].keys()
    assert not (out / "tool-localization.json").exists()
    invalid = _labels(sheet, ticket, dict(label, calls=[1]))
    with pytest.raises(ValueError):
        pairs.score(sheet, sheet / "grades.json", tmp_path / "invalid", first_errors=invalid)
    assert not (tmp_path / "invalid").exists()


@pytest.mark.parametrize(
    "calls,overlap,exact",
    [([3], False, False), ([2], True, False), ([2, 1], True, True), ([1, 2, 3], True, False)],
)
def test_a_correct_turn_can_still_have_wrong_or_incomplete_calls(parallel, tmp_path, calls, overlap, exact):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    baseline, tools = _score(sheet, ticket, {"kind": "tool", "turns": [1, 1], "calls": calls})
    assert baseline["comparable"] == 0 and baseline["missed_tool"] == 1
    assert baseline["call_metrics"] == {
        "labeled": 1,
        "blocked": 0,
        "missed": 1,
        "compared": 0,
        "overlap": 0,
        "exact": 0,
        "tied": 0,
    }
    assert baseline["runs"][ticket]["call_exact"] is None
    assert baseline["runs"][ticket]["call_overlap"] is None
    assert tools["comparable"] == tools["in_interval"] == 1
    assert tools["missed_tool"] == tools["blocked_tool"] == tools["flags_on_none"] == 0
    assert tools["call_metrics"] == {
        "labeled": 1,
        "blocked": 0,
        "missed": 0,
        "compared": 1,
        "overlap": int(overlap),
        "exact": int(exact),
        "tied": 1,
    }
    run = tools["runs"][ticket]
    assert {v["call"] for v in run["suspects"]} == {1, 2}
    assert run["call_overlap"] is overlap and run["call_exact"] is exact


def test_first_visible_is_separate_from_scored_issue_order_and_archive_order(tmp_path):
    raw = _raw([_table()], [_table()])
    system, user, first, slow, second, fast, final = raw["messages"]
    pause = {"role": "assistant", "content": PRIVATE, "token_count": 1}
    raw.update(messages=[system, user, first, second, fast, pause, slow, final], num_llm_calls=4)
    raw["tool_calls"].reverse()
    src, batch, ticket = _batch(tmp_path, raw)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    row = read_response(sheet / "private.json")["runs"][ticket]
    assert row["call_turns"] == [2, 1]
    _, tools = _score(sheet, ticket, {"kind": "tool", "turns": [1, 1], "calls": [2]})
    run = tools["runs"][ticket]
    assert [(v["call"], v["visible_from"]) for v in run["suspects"]] == [(2, 4)]
    assert [(v["call"], v["visible_from"]) for v in run["first_visible"]] == [(1, 3)]
    assert run["call_exact"] is True and tools["call_metrics"]["tied"] == 0
    assert tools["in_interval"] == 1


def test_turn_only_judgment_does_not_count_as_call_supervision(parallel, tmp_path):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    baseline, tools = _score(sheet, ticket, {"kind": "tool", "turns": [1, 1]})
    assert tools["in_interval"] == 1
    for report in (baseline, tools):
        assert not any(report["call_metrics"].values())
        assert report["runs"][ticket]["call_overlap"] is None
        assert report["runs"][ticket]["call_exact"] is None


@pytest.mark.parametrize(
    "label",
    [
        *(
            {"kind": "tool", "turns": [1, 1], "calls": value}
            for value in (None, [], 1, "1", [False], [True], [1.0], ["1"], [0], [-1], [5], [1, 1], [1, 4])
        ),
        {"kind": "none", "calls": [1]},
        {"kind": "decision", "turns": [1, 1], "calls": [1]},
        {"kind": "report", "turns": [1, 1], "calls": [1]},
    ],
)
def test_unbound_call_labels_stop_before_creating_results(parallel, tmp_path, label):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    invalid = _labels(sheet, ticket, label)
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.score(sheet, sheet / "grades.json", out, first_errors=invalid)
    assert not out.exists()


def test_use_only_jointly_eligible_labels_and_count_both_misses(tmp_path):
    src, batch, sheet, out = [tmp_path / k for k in ("src", "batch", "blind", "results")]
    src.mkdir()
    target = {"kind": "tool", "turns": [1, 1], "calls": [2]}
    clean = log_trace([("success", ARGS, "synthetic")])
    cases = [
        (_combined(), target),
        (_combined(), {"kind": "tool", "turns": [2, 2], "calls": [1]}),
        (_combined(parallel=True), {"kind": "tool", "turns": [1, 1], "calls": [1]}),
        (clean, {"kind": "tool", "turns": [1, 1], "calls": [1]}),
        (dict(_combined(), num_compactions=1), target),
        (_raw([_table()]), {"kind": "none"}),
        (_combined(), {"kind": "none"}),
        (dict(_combined(), num_compactions=1), {"kind": "none"}),
        (clean, {"kind": "none"}),
        (_combined(), {"kind": "report", "turns": [3, 3]}),
        (_combined(), {"kind": "decision", "turns": [1, 1]}),
        (_combined(), None),
        (_combined(), {"kind": "tool", "turns": [1, 2]}),
    ]
    labels = {}
    for repeat, (raw, label) in enumerate(cases, 1):
        name = f"FL01-r{repeat}.json"
        labels[name] = label
        save(src / name, raw)
    review.prepare(src, batch)
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    data = read_response(sheet / "first-errors.json")
    for ticket, row in read_response(sheet / "private.json")["runs"].items():
        data["first_errors"][ticket] = labels[row["source"]]
    save(tmp_path / "marks.json", data)
    summary = pairs.score(sheet, sheet / "grades.json", out, first_errors=tmp_path / "marks.json")
    assert summary["arms"]["baseline"]["paired"] == 0
    old = read_response(out / "localization.json")
    new = read_response(out / "tool-localization.json")
    assert old["flags_on_none"] == new["flags_on_none"] == 2
    assert old["blocked_tool"] == 0 and new["blocked_tool"] == 1
    assert new["call_metrics"] == {
        "labeled": 5,
        "blocked": 1,
        "missed": 1,
        "compared": 3,
        "overlap": 2,
        "exact": 1,
        "tied": 1,
    }
    assert read_response(out / "localization-comparison.json") == {
        "in_interval": {"eligible": 5, "both": 2, "baseline_only": 1, "evidence_only": 1, "neither": 1},
        "call_overlap": {"eligible": 4, "both": 1, "baseline_only": 1, "evidence_only": 1, "neither": 1},
        "call_exact": {"eligible": 4, "both": 0, "baseline_only": 2, "evidence_only": 1, "neither": 1},
        "flags_on_none": {"eligible": 3, "both": 1, "baseline_only": 0, "evidence_only": 1, "neither": 1},
    }


def test_scores_do_not_move_when_independent_labels_change(parallel, tmp_path):
    src, batch, ticket = parallel
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    grades = read_response(sheet / "grades.json")
    grades["grades"] = dict.fromkeys(grades["grades"], True)
    save(tmp_path / "marks.json", grades)
    for folder, label in (("unknown", None), ("judged", {"kind": "tool", "turns": [1, 1], "calls": [3]})):
        pairs.score(
            sheet, tmp_path / "marks.json", tmp_path / folder, first_errors=_labels(sheet, ticket, label)
        )
    for file in ("summary.json", "pairs.json"):
        assert (tmp_path / "unknown" / file).read_bytes() == (tmp_path / "judged" / file).read_bytes()
    assert not any(
        row["eligible"] for row in read_response(tmp_path / "unknown/localization-comparison.json").values()
    )


@pytest.mark.parametrize("change", ["batch", "source", "key"])
def test_prediction_and_independent_labels_are_bound_to_the_same_batch(parallel, tmp_path, change):
    src, batch, ticket = parallel
    sheet, out = tmp_path / "blind", tmp_path / "result"
    if change == "source":
        save(src / "FL01-r1.json", _raw([_table()]))
        with pytest.raises(ValueError):
            pairs.prepare(batch, sheet, source=src, tool_evidence=True)
        assert not sheet.exists()
        return
    pairs.prepare(batch, sheet, source=src, tool_evidence=True)
    if change == "key":
        key = read_response(sheet / "private.json")
        key["runs"][ticket]["tool_evidence"]["first"] = []
        save(sheet / "private.json", key)
    else:
        pairs.prepare(batch, tmp_path / "other", source=src, tool_evidence=True)
        save(sheet / "first-errors.json", read_response(tmp_path / "other/first-errors.json"))
    with pytest.raises(ValueError):
        pairs.score(sheet, sheet / "grades.json", out, first_errors=sheet / "first-errors.json")
    assert not out.exists()
