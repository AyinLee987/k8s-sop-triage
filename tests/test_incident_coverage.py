"""Synthetic blind sheets and reader labels only."""

import json

import pytest

from scripts import incident_coverage as coverage
from scripts import redecision as trial
from triage import redecision_grades as blind
from triage.redecision import digest


@pytest.fixture
def marking(tmp_path, monkeypatch):
    # Exercise the real aliasing, deduplication and verification with dummy standards.
    monkeypatch.setattr(blind, "_standards", lambda ids: {sid: {} for sid in ids})
    monkeypatch.setattr(
        blind.holmes_io, "read_response", lambda _: {"per_cause": {}, "per_run": {}}
    )

    def prepare(draft=True):
        a = {"root_causes": [], "explanation": "synthetic refusal"}
        b = {"root_causes": [], "explanation": "synthetic delay"}
        rows = [
            {
                "sid": "FL02",
                "repeat": i,
                "prefix": digest(i),
                "plain": left,
                "coached": right,
                **({"draft": a} if draft else {}),
            }
            for i, (left, right) in enumerate(((a, b), (b, a), (a, a)), 1)
        ]
        sheet, key = blind.prepare(rows, seed=123)
        trial._write(tmp_path / "sheet.json", sheet)
        trial._write(tmp_path / "key.json", key)
        answers = sheet["answers"]
        labels = {
            code: {
                "mentions": answer == a,
                "explains": answer == a,
                "as_cause": False,
                "separate": answer == b,
            }
            for code, answer in answers.items()
        }
        return {"digest": digest(answers), "labels": labels}

    return prepare


def _reject(tmp_path, capsys, flag, path):
    with pytest.raises(SystemExit) as exc:
        coverage.main([str(tmp_path), flag, str(path)])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "Could not verify the incident coverage review.\n"


def test_export_is_answers_only_and_exclusive(tmp_path, marking, capsys):
    response = marking()
    target = tmp_path / "reader.json"
    coverage.main([str(tmp_path), "--out", str(target)])
    assert json.loads(capsys.readouterr().out) == {"distinct_answers": 2}
    assert trial._read(target) == {
        "answers": trial._read(tmp_path / "sheet.json")["answers"],
        "digest": response["digest"],
    }
    _reject(tmp_path, capsys, "--out", tmp_path / "key.json")
    assert "pairs" in trial._read(tmp_path / "key.json")


@pytest.mark.parametrize("draft", [True, False])
def test_restores_multiplicity_and_matched_changes(tmp_path, marking, capsys, draft):
    response = marking(draft)
    path = tmp_path / "labels.json"
    trial._write(path, response)
    coverage.main([str(tmp_path), "--labels", str(path)])
    raw = capsys.readouterr().out
    report = json.loads(raw)
    assert report["questions"] == 1 and report["runs_per_arm"] == 3
    assert report["distinct_answers"] == 2
    assert (
        report["arms"]["plain"]
        == report["arms"]["coached"]
        == {
            "mentions": 2,
            "explains": 2,
            "as_cause": 0,
            "separate": 1,
        }
    )
    event = report["events"]["explains"]
    assert event["left_only"] == event["right_only"] == event["both"] == 1
    assert event["net"] == 0 and event["questions_tied"] == 1
    assert report["events"]["as_cause"]["neither"] == 3
    if draft:
        assert report["arms"]["draft"]["mentions"] == 3
        assert report["from_draft"]["plain"]["mentions"]["left_only"] == 1
        assert report["from_draft"]["coached"]["separate"]["right_only"] == 1
    else:
        assert "draft" not in raw

    key = trial._read(tmp_path / "key.json")
    assert len(report["pairs"]) == 3
    for pair in report["pairs"]:
        entry = key["pairs"][pair["pair"]]
        for arm in report["arms"]:
            assert pair[arm] == response["labels"][entry[arm]]
        assert entry["prefix"] not in raw
    for marker in ("synthetic", "FL02", "seed", "Q1-", "repeat", response["digest"]):
        assert marker not in raw


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r.update(digest=digest("different answers")),
        lambda r: r.update(extra=True),
        lambda r: r["labels"].pop("Q1-A"),
        lambda r: r["labels"].update(other={}),
        lambda r: r["labels"]["Q1-A"].pop("mentions"),
        lambda r: r["labels"]["Q1-A"].update(note="synthetic"),
        lambda r: r["labels"]["Q1-A"].update(mentions=1),
        lambda r: r["labels"]["Q1-A"].update(explains="true"),
        lambda r: r["labels"]["Q1-A"].update(as_cause=None),
    ],
)
def test_labels_are_bound_complete_and_strict(tmp_path, marking, capsys, mutate):
    response = marking()
    mutate(response)
    path = tmp_path / "labels.json"
    trial._write(path, response)
    _reject(tmp_path, capsys, "--labels", path)


@pytest.mark.parametrize("name", ["sheet.json", "key.json"])
def test_verifies_before_export_and_report(tmp_path, marking, capsys, name):
    labels = tmp_path / "labels.json"
    trial._write(labels, marking())
    path = tmp_path / name
    value = trial._read(path)
    value["packet_id"] = digest("different receipt")
    path.write_text(json.dumps(value), encoding="utf8")
    target = tmp_path / "reader.json"
    _reject(tmp_path, capsys, "--out", target)
    assert not target.exists()
    _reject(tmp_path, capsys, "--labels", labels)
