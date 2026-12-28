"""Synthetic field-local citations and the public, text-free reading ledger."""

import csv
import json
from collections import Counter

import pytest

from scripts import contrary_claims as c

ITEM = {
    "cause": "明确排除甲",
    "explains": "另有证据",
    "evidence": ["明确排除甲", "只能归于乙"],
    "alternatives": [
        {"why_not_ruled_out": "仍未排除甲"},
        {"why_not_ruled_out": "无法区分乙丙"},
    ],
}
VOTE = {
    "id": 1,
    "alt": 0,
    "label": "A",
    "field": "cause",
    "claim": "排除甲",
    "open": "未排除甲",
}
UNKNOWN = {"id": 1, "alt": 1, "label": "U", "field": "", "claim": "", "open": ""}
U = ("U", "", -1, -1, -1, -1)


def test_unique_exact_span_in_one_decoded_field():
    text = "甲" * 180
    assert c.span("前" + text, text) == (1, 181)
    for bad in (None, "", " ", "甲", "甲" * 179, "前" + text, "后"):
        assert c.span("前" + text + " ", bad) == c.NONE
    assert c.locate(ITEM, 0, VOTE) == ("A", "cause", 2, 5, 1, 5)
    vote = VOTE | {
        "label": "B",
        "field": "evidence.1",
        "claim": "只能",
        "open": "无法区分",
    }
    assert c.locate(ITEM, 1, vote) == ("B", "evidence.1", 0, 2, 0, 4)
    assert c.locate(ITEM, 0, vote)[4:] == c.NONE
    assert c.locate(ITEM, 0, VOTE | {"field": "explains"})[2:4] == c.NONE


@pytest.mark.parametrize("index", [-1, 2, True, 0.0, "0"])
def test_strict_alternative_index(index):
    with pytest.raises(ValueError, match="alternative"):
        c.locate(ITEM, index, VOTE)


@pytest.mark.parametrize(
    "change",
    [
        {"field": "evidence.2"},
        {"field": "evidence"},
        {"field": "alternatives.0"},
        {"label": "C"},
        {"label": "N"},
        {"label": "U"},
    ],
)
def test_invalid_field_type_or_negative_with_citations(change):
    with pytest.raises(ValueError):
        c.locate(ITEM, 0, VOTE | change)


def test_shared_needs_same_type_field_and_two_nonempty_intersections():
    a = ("B", "explains", 2, 6, 0, 5)
    b = ("B", "explains", 1, 3, 4, 8)
    assert c.shared(a, b) == c.shared(b, a) == ("B", "explains", 2, 3, 4, 5)
    n = c.locate(ITEM, 1, UNKNOWN | {"label": "N"})
    assert c.shared(n, n) == n
    assert c.shared(U, U) == c.shared(n, U) == U
    for other in (
        n,
        U,
        ("A", *b[1:]),
        ("B", "cause", *b[2:]),
        (*b[:2], 0, 2, 4, 8),
        (*b[:4], 5, 8),
    ):
        assert c.shared(a, other) == U


def test_synthetic_votes_require_complete_unique_bound_pairs(tmp_path):
    folder = tmp_path / "A"
    folder.mkdir()
    case = folder / "01.json"
    case.write_bytes(c.h.encode(ITEM).encode())

    def read(*rows):
        (folder / "votes.jsonl").write_text(
            "\n".join(map(json.dumps, rows)), encoding="utf8"
        )
        return c.votes(tmp_path, "A", {("case", 0): ITEM})

    assert read(UNKNOWN, VOTE)["case", 0, 1] == U
    for rows in (
        (VOTE,),
        (VOTE, VOTE),
        (VOTE | {"id": True}, UNKNOWN),
        (VOTE | {"claim": "另有证据"}, UNKNOWN),
        (VOTE | {"open": "乙丙"}, UNKNOWN),
    ):
        with pytest.raises(ValueError):
            read(*rows)
    case.write_bytes(b"{}")
    with pytest.raises(ValueError, match="altered case"):
        read(VOTE, UNKNOWN)


def _reading(row, reader):
    keys = ("label", "field", "left", "right", "begin", "end")
    label, field, *coords = (row[f"{reader}_{key}"] for key in keys)
    return label, field, *map(int, coords)


def test_recompute_public_counts_from_both_readers():
    with (c.ROOT / "CONTRARY_CLAIMS.csv").open(encoding="utf8", newline="") as stream:
        table = csv.DictReader(stream)
        assert tuple(table.fieldnames) == c.FIELDS
        rows = list(table)
    roots = {(r["run"], r["root"]) for r in rows}
    assert len({run for run, _ in roots}) == 20
    assert len(roots) == 24
    assert len({(r["run"], r["root"], r["alt"]) for r in rows}) == len(rows)
    labels = Counter()
    for row in rows:
        a, b = (_reading(row, reader) for reader in "ab")
        if row["alt"] == "-1":
            assert a == b == ("", "", -1, -1, -1, -1)
            label = "absent"
        else:
            label = c.shared(a, b)[0]
            assert label == a[0] == b[0]
        assert label == row["reference"]
        labels[label] += 1
    assert labels == {"A": 1, "B": 2, "U": 1, "N": 28, "absent": 4}
    assert len({(r["run"], r["root"]) for r in rows if r["alt"] != "-1"}) == 20
