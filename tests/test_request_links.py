import csv
import json
from collections import Counter
from pathlib import Path

import pytest

from scripts import request_links as m


def row(**kwargs):
    values = {
        "id": "01",
        "grade": "X",
        "basis": "T",
        "quote": "A to B",
        "decision": "slow",
        "note": "reviewed",
    }
    return values | kwargs


def test_quote_and_decision_are_separate():
    assert m.read_vote("A to B slow", row()) == ("X", "T", 0, 6, 7, 11)
    assert not m.overlaps((0, 6), (6, 7))
    assert not m.overlaps((-1, -1), (-1, -1))
    assert m.overlaps((0, 6), (3, 7))
    assert m.read_vote("A to B", row(grade="P", basis="-", decision=""))[-2:] == (
        -1,
        -1,
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"grade": "XY"},
        {"basis": "-"},
        {"quote": " "},
        {"quote": "B"},
        {"grade": "Y"},
        {"decision": ""},
        {"quote": "C"},
        {"extra": True},
        {"quote": 4},
    ],
)
def test_unbound_or_inconsistent_vote(changes):
    with pytest.raises(ValueError):
        m.read_vote("A to B slow B", row(**changes))


def test_quoted_clock_does_not_pick_prose(monkeypatch):
    value = 'quote "08:00:00.000" and 08:00:00.001'
    report = {"root_causes": [{"object": "x", "evidence": [value]}]}
    monkeypatch.setattr(m.trajectory, "_final_report", lambda obj: (report, "complete"))
    text = value + "\n" + json.dumps(report)
    state, spans, n = m.clock_spans(text)
    assert state == "complete" and n == 2 and list(spans) == ["0.0"]
    start, end = spans["0.0"]
    assert start > len(value) and json.loads(text[start - 1 : end + 1]) == value
    with pytest.raises(ValueError, match="ambiguous"):
        m.clock_spans(text + text)


def test_blind_replay_rejects_changed_text_or_duplicate(tmp_path):
    papers = {f"k{i:02}": "A to B slow " + str(i) for i in range(24)}
    m.pack(tmp_path, papers)
    assert m.deck(papers, "a") != m.deck(papers, "b")
    for part in range(1, 4):
        path = tmp_path / "a" / str(part)
        lines = [json.dumps(row(id=p.stem)) for p in path.glob("*.txt")]
        (path / "votes.jsonl").write_text("\n".join(lines) + "\n", encoding="utf8")
    assert m.read(tmp_path, papers, "a").keys() == papers.keys()
    with (path / "votes.jsonl").open("a", encoding="utf8") as file:
        file.write(lines[0] + "\n")
    with pytest.raises(ValueError, match="duplicate"):
        m.read(tmp_path, papers, "a")
    (tmp_path / "a" / "1" / "01.txt").write_text("new", encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        m.read(tmp_path, papers, "a")


def test_public_record_reconciles():
    path = Path(__file__).resolve().parents[1] / "docs" / "REQUEST_LINKS.csv"
    with path.open(encoding="utf8", newline="") as file:
        reader = csv.DictReader(file)
        assert tuple(reader.fieldnames) == m.HEADER
        data = list(reader)
    assert len(data) == len({r["run"] for r in data}) == 24
    assert Counter(r["review"] for r in data) == {
        "segment": 9,
        "claimed_key": 1,
        "spacing": 1,
        "different": 4,
        "rollout": 1,
        "shared_error": 1,
        "other": 7,
    }
    for r in data:
        assert m.REVIEW.get(r["run"], ("other", "")) == (r["review"], r["clock_field"])
    rows = [r for r in data if r["review"] in {"segment", "spacing", "claimed_key"}]
    assert len(rows) == 11 and len({r["run"][:4] for r in rows}) == 5
    assert sum(r["parse"] == "complete" for r in rows) == 8
    assert sum(bool(r["clock_field"]) for r in rows) == 7
    assert sum(r["overlap"] == "1" for r in rows) == 10
