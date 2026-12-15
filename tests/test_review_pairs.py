"""Only generated local traces and synthetic judgments, through the actual batch protocol."""

import json

import pytest
from test_trajectory_review import ARGS, log_trace, sidecar_record

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage.holmes_io import read_response
from triage.reviewer import propose


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


@pytest.fixture
def inputs(tmp_path):
    src, batch, replies, receipts, remote = [tmp_path / n for n in ("src", "batch", "replies", "receipts", "remote")]
    for path in (src, replies, receipts):
        path.mkdir()
    failed = ("no_data", {**ARGS, "filter": "null"}, "No logs")
    good = ("success", ARGS, "visible line")
    for name in ("FL01-r1", "FL01-r2", "FL03-r1", "FL04-r1"):
        raw = sidecar_record()
        raw["prompt"] = "private-prompt"
        save(src / f"{name}.json", raw)
    save(src / "FL02-r1.json", log_trace([failed, ("error", "{", "bad")], [good]))
    save(src / "FL05-r1.json", {"result": "not a report"})
    save(src / "FL06-r1.json", {"record_only": True})
    review.prepare(src, batch)
    tickets = {}
    for ticket, entry in read_response(batch / "local/index.json").items():
        name = entry["source"].split(".")[0]
        tickets[name] = ticket
        task = read_response(batch / "packets" / f"{ticket}.json")
        reply = propose(task)
        if name == "FL01-r2":
            reply["edits"] = []
        if name != "FL05-r1":
            save(receipts / f"{ticket}.json", {"digest": task["digest"], "model_requested": name != "FL06-r1"})
        if name not in ("FL03-r1", "FL05-r1"):
            save(replies / f"{ticket}.json", reply)
    review.reconcile(src, batch, replies, remote)
    return src, batch, remote, receipts, tickets


def test_blind_cli_grades_are_paired_by_run_then_grouped_by_question(inputs, tmp_path):
    src, batch, remote, receipts, tickets = inputs
    sheet, out = tmp_path / "blind", tmp_path / "results"
    assert pairs.main(["prepare", str(batch), "--reconciled", f"targeted={remote}", "--receipts",
                       f"targeted={receipts}", "--source", str(src), "--out", str(sheet)]) == 0
    key = read_response(sheet / "private.json")
    reports = read_response(sheet / "reports.json")
    scores = read_response(sheet / "grades.json")
    labels = read_response(sheet / "first-errors.json")
    assert reports["answers"].keys() == scores["grades"].keys()
    assert set(scores["grades"].values()) == {None}
    for private in ["FL01", "targeted", "private-prompt", "evidence_calls", "observed_pod_limits",
                    "next_check", "packet_digest", "tool_calls", *tickets.values()]:
        assert private not in json.dumps([reports, scores])
    for name, ticket in tickets.items():
        row = key["runs"][ticket]
        if row["original"] is None:
            assert row["state"] in {"abstain", "record_only"}
            continue
        scores["grades"][row["original"]] = name in {"FL01-r2", "FL02-r1"}
        candidate = row["arms"]["baseline"]["code"]
        if name == "FL01-r1":
            assert candidate != row["original"] and candidate == row["arms"]["targeted"]["code"]
            scores["grades"][candidate] = True
        if name == "FL01-r2":
            assert row["arms"]["targeted"]["code"] == row["original"]
            scores["grades"][candidate] = False
        if name == "FL03-r1":
            assert row["arms"]["targeted"]["code"] is None
            scores["grades"][candidate] = True
    labels["first_errors"].update({
        tickets["FL01-r1"]: {"kind": "tool", "turns": [1, 2]},
        tickets["FL01-r2"]: {"kind": "report", "turns": [3, 3]},
        tickets["FL02-r1"]: {"kind": "tool", "turns": [1, 1]},
        tickets["FL03-r1"]: {"kind": "none"},
    })
    save(tmp_path / "marks.json", scores)
    save(tmp_path / "first.json", labels)
    assert pairs.main(["score", str(sheet), "--grades", str(tmp_path / "marks.json"),
                       "--first-errors", str(tmp_path / "first.json"), "--out", str(out)]) == 0
    result = read_response(out / "summary.json")
    rows = read_response(out / "pairs.json")
    assert rows[tickets["FL01-r2"]]["arms"]["baseline"]["outcome"] == "regressed"
    assert rows[tickets["FL01-r2"]]["arms"]["targeted"]["outcome"] == "kept_pass"
    assert rows[tickets["FL03-r1"]]["arms"]["targeted"]["outcome"] == "missing"
    assert result["questions"] == 6 and result["runs"] == 7
    assert result["complete_questions"] == ["FL01", "FL02"]
    a, b = result["arms"]["baseline"], result["arms"]["targeted"]
    assert (a["fixed"], a["regressed"], a["paired"], a["requests_reserved"]) == (2, 1, 4, 0)
    assert (b["changed"], b["unchanged"], b["paired"], b["unjudged"]) == (2, 2, 3, 1)
    assert (b["fixed"], b["regressed"], b["kept_pass"], b["kept_fail"]) == (1, 0, 2, 0)
    assert (b["abstain"], b["record_only"], b["missing"], b["no_reply"]) == (1, 1, 1, 2)
    assert (b["requests_reserved"], b["requests_unknown"]) == (5, 1)
    assert a["before_question_mean"] == b["before_question_mean"] == 0.75
    assert a["after_question_mean"] == 0.75 and b["after_question_mean"] == 1
    assert a["after_all_correct"] == 1 and b["after_all_correct"] == 2
    location = read_response(out / "localization.json")
    assert (location["comparable"], location["in_interval"], location["missed_tool"]) == (1, 1, 1)
    suspects = location["runs"][tickets["FL02-r1"]]["suspects"]
    assert sorted((s["call"], s["visible_from"]) for s in suspects) == [(1, 3), (2, 2)]


def test_absent_arm_has_no_rates_and_tool_error_interval_is_not_the_control_call(inputs, tmp_path):
    src, batch, remote, receipts, tickets = inputs
    empty = tmp_path / "no-replies"
    empty.mkdir()
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, reconciled={"general": empty, "targeted": remote},
                  receipts={"general": receipts})
    marks = read_response(sheet / "grades.json")
    marks["grades"] = dict.fromkeys(marks["grades"], True)
    labels = read_response(sheet / "first-errors.json")
    labels["first_errors"][tickets["FL02-r1"]] = {"kind": "tool", "turns": [2, 2]}
    save(tmp_path / "marks.json", marks)
    save(tmp_path / "labels.json", labels)
    out = tmp_path / "summary"
    report = pairs.score(sheet, tmp_path / "marks.json", out, first_errors=tmp_path / "labels.json")
    assert not report["complete_questions"]
    assert report["arms"]["targeted"]["after_question_mean"] is None
    general = report["arms"]["general"]
    assert (general["requests_reserved"], general["no_reply"], general["paired"]) == (5, 7, 0)
    location = read_response(out / "localization.json")
    assert location["comparable"] == location["mean_distance"] == 1
    assert location["in_interval"] == 0


def test_no_raw_files_needed_and_missing_grades_never_get_imputed(inputs, tmp_path):
    _, batch, remote, _, _ = inputs
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, reconciled={"targeted": remote})
    assert not (sheet / "reports.json").exists()
    result = pairs.score(sheet, sheet / "grades.json", tmp_path / "summary")
    assert not result["complete_questions"]
    for stats in result["arms"].values():
        assert stats["paired"] == 0 and stats["after_question_mean"] is None and stats["after_all_correct"] is None
    assert result["arms"]["targeted"]["requests_unknown"] == 7
    with pytest.raises(FileExistsError):
        pairs.prepare(batch, sheet)


@pytest.mark.parametrize("bad", ["source", "packet", "local", "reply", "summary", "receipt", "orphan"])
def test_mismatched_inputs_stop_before_writing_a_sheet(inputs, tmp_path, bad):
    src, batch, remote, receipts, tickets = inputs
    key = tickets["FL01-r1"]
    path = {"source": src / "FL01-r1.json", "packet": batch / "packets" / f"{key}.json",
            "local": batch / "local" / key / "candidate.json", "reply": remote / f"{key}.json",
            "summary": remote / "summary.json", "receipt": receipts / f"{key}.json",
            "orphan": remote / "unrelated.json"}[bad]
    value = {} if bad == "orphan" else read_response(path)
    field = {"summary": "received", "source": "prompt", "packet": "digest", "receipt": "digest"}.get(bad, "packet_digest")
    value[field] = "stale"
    save(path, value)
    out = tmp_path / "no"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src, reconciled={"remote": remote}, receipts={"remote": receipts})
    assert not out.exists()


@pytest.mark.parametrize("wrong", ["other_sheet", "bool", "unknown", "out_of_range", "reversed", "not_tool"])
def test_stale_or_invalid_independent_labels_rejected(inputs, tmp_path, wrong):
    _, batch, _, _, tickets = inputs
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet)
    scores = read_response(sheet / "grades.json")
    labels = read_response(sheet / "first-errors.json")
    if wrong == "other_sheet":
        scores["batch"] = "wrong"
    elif wrong == "bool":
        scores["grades"][next(iter(scores["grades"]))] = 1
    elif wrong == "unknown":
        scores["grades"]["unknown"] = True
    else:
        turns = {"out_of_range": [1, 200], "reversed": [2, 1], "not_tool": [3, 3]}[wrong]
        labels["first_errors"][tickets["FL01-r1"]] = {"kind": "tool", "turns": turns}
    save(tmp_path / "marks.json", scores)
    save(tmp_path / "labels.json", labels)
    with pytest.raises(ValueError):
        pairs.score(sheet, tmp_path / "marks.json", tmp_path / "no", first_errors=tmp_path / "labels.json")
