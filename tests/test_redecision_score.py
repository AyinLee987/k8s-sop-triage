"""End-to-end private FL handshake. Diagnoses and judgments here are synthetic."""

import json

import pytest
from test_redecision_grades import _answer, _grades, _pair

from scripts import redecision as trial
from scripts import redecision_score as scoring
from triage import holmes_io
from triage import redecision_grades as blind


@pytest.mark.parametrize("reverse", [False, True])
def test_equal_answers_keep_independent_delivery_by_arm_and_repeat(reverse):
    pairs = [_pair(repeat=i, left="同一答案", right="同一答案") for i in (1, 2)]
    sheet, key = blind.prepare(pairs, seed=42)
    assert len(sheet["answers"]) == 1
    report = blind.score(sheet, key, _grades(sheet))
    by_prefix = {
        pairs[0]["prefix"]: {"plain": "stopped", "coached": "delivered"},
        pairs[1]["prefix"]: {"plain": "unavailable", "coached": "stopped"},
    }
    if reverse:
        by_prefix = {k: dict(reversed(tuple(v.items()))) for k, v in by_prefix.items()}
    result = scoring._attach_delivery(report, key, by_prefix)
    for row in result["pairs"]:
        expected = by_prefix[key["pairs"][row["pair"]]["prefix"]]
        assert {a: row[a]["receipt"] for a in ("plain", "coached")} == expected
    assert result["events"]["delivered"]["right_only"] == 1
    assert result["events"]["delivered"]["neither"] == 1
    assert result["events"]["pass"]["both"] == 2
    assert result["arms"]["plain"]["receipts"] == {
        "delivered": 0,
        "unavailable": 1,
        "stopped": 1,
    }
    assert result["arms"]["coached"]["receipts"] == {
        "delivered": 1,
        "unavailable": 0,
        "stopped": 1,
    }


def _study(tmp_path):
    folder = tmp_path / "choices"
    plan = trial.prepare(folder)
    cases, mapping = trial.load(folder, plan["binding"])
    receipts = {}
    for ticket, row in mapping.items():
        sub = folder / ticket
        _, _, cut, history, _ = cases[row["case"]]
        decision = {"stop": True}
        if row["arm"] == "coached":
            batch = history[cut].get("tool_calls")
            if batch:
                fn = batch[0]["function"]
                decision = {
                    "tool": fn["name"],
                    "params": holmes_io.parse_object(fn["arguments"]),
                }
            else:
                decision = {"tool": "other", "params": {}}
        trial._write(sub / "decision.json", decision)
        receipts[ticket] = trial.reveal(folder, plan["binding"], ticket)["binding"]
        trial._write(
            sub / "answer.json", _answer("甲" if row["arm"] == "plain" else "乙")
        )
    manifest = {"binding": plan["binding"], "receipts": receipts}
    out = tmp_path / "grading"
    summary = scoring.prepare(folder, manifest, out)
    assert summary["distinct_answers"] == 8
    sheet = trial._read(out / "sheet.json")
    assert summary["packet_id"] == sheet["packet_id"]
    return folder, manifest, out, _grades(sheet)


def test_full_private_sheet_resolves_coverage_without_censoring_outcomes(tmp_path):
    folder, manifest, out, grades = _study(tmp_path)
    result = scoring.score(folder, manifest, out, grades)
    assert result["events"]["delivered"]["right_only"] == 3
    assert result["events"]["delivered"]["neither"] == 1
    assert result["events"]["pass"]["both"] == 4
    assert result["arms"]["coached"]["receipts"] == {
        "delivered": 3,
        "unavailable": 1,
        "stopped": 0,
    }
    assert result["arms"]["plain"]["receipts"] == {
        "delivered": 0,
        "unavailable": 0,
        "stopped": 4,
    }
    text = json.dumps(result, ensure_ascii=False)
    assert not any(
        s in text
        for s in ("FL0", "FL1", "decision.json", "甲", "乙", "pod_name", "reply")
    )
    with pytest.raises(FileExistsError):
        scoring.prepare(folder, manifest, out)


@pytest.mark.parametrize("fault", ["answer", "key", "sheet", "manifest", "extra"])
def test_grading_cannot_silently_detach_a_published_pair(tmp_path, fault, monkeypatch):
    # Keep this test focused on the score binding. The end-to-end test above
    # verifies the archive on every step, including all eight delivery requests.
    frozen = trial.cohort()
    monkeypatch.setattr(trial, "cohort", lambda: frozen)
    folder, manifest, out, grades = _study(tmp_path)
    if fault == "answer":
        path = folder / next(iter(manifest["receipts"])) / "answer.json"
        path.write_text(json.dumps(_answer("新答案")), encoding="utf8")
    elif fault in ("key", "sheet"):
        (out / f"{fault}.json").write_text("{}", encoding="utf8")
    elif fault == "manifest":
        manifest["binding"] = "0" * 64
    else:
        manifest["leak"] = "discard"
    with pytest.raises((ValueError, KeyError)):
        scoring.score(folder, manifest, out, grades)
