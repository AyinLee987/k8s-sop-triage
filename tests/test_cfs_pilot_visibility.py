import csv

import pytest

from scripts import cfs_pilot_visibility as p


def test_early_statements_ignore_private_text_and_future_evidence():
    turns = [
        {"content": "first", "tool_calls": [{}]},
        {"content": ""},
        {"reasoning": "secret"},
        {"content": "visible", "tool_calls": [{}]},
        {"content": "final"},
    ]
    assert p.exposed(turns, [2, 5]) == [4]
    assert p.exposed(turns, [5]) == []


@pytest.mark.parametrize(
    ("turns", "seen"),
    [
        ([{"content": "done"}], []),
        ([{"tool_calls": [{}]}], [1]),
        ([{"content": ["other"]}, {}], [2]),
        ([{}], [True]),
        ([{}], [2]),
    ],
)
def test_unverified_records_do_not_become_negative_evidence(turns, seen):
    with pytest.raises(ValueError):
        p.exposed(turns, seen)


def test_pinned_real_pilots():
    rows = [{"run": run, **p.screen(raw)} for run, raw in p.verified()]
    contents = p.summarize(rows)
    assert contents["upper_bound_cases"] == ["FL01"]
    assert contents["public_after"] == 11 and contents["metric_calls"] == 32
    assert contents["old_eligible"] == 17
    with (p.ROOT / "docs" / "CFS_PILOT_VISIBILITY.csv").open(
        encoding="utf8", newline=""
    ) as stream:
        assert list(csv.DictReader(stream)) == [
            {k: str(v) if v is not None else "" for k, v in row.items()} for row in rows
        ]


def test_wrong_source_manifest_stops_before_first_read(monkeypatch):
    monkeypatch.setattr(p, "MANIFEST", "changed")
    with pytest.raises(ValueError, match="manifest"):
        next(p.verified())
