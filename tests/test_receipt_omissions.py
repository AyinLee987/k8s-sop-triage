import csv
from pathlib import Path

import pytest

from scripts.receipt_omissions import LIMIT, MARKER, clip, fragments, hits


def test_visible_contiguous_match_not_a_splice_or_marker():
    raw = "a" * LIMIT + "b" * LIMIT
    visible = fragments(raw, clip(raw))
    assert len(visible) == 2
    assert hits(visible, "aabb") == 0
    assert hits(visible, MARKER) == 0
    assert hits((raw,), "aabb") == 1
    with pytest.raises(ValueError, match="delivery"):
        fragments(raw, raw)


def test_overlapping_quotes_and_unicode_remain_literal():
    s = "界[.]*界[.]*界"
    assert hits(fragments(s, s), "界[.]*界") == 2
    assert len(fragments("界" * LIMIT, "界" * LIMIT)) == 1


def test_reused_pages_are_not_independent_and_original_decisions_match():
    root = Path(__file__).resolve().parents[1] / "docs"

    def read(name):
        with (root / name).open(encoding="utf8", newline="") as f:
            return {(x["case"], x["arm"]): x for x in csv.DictReader(f)}

    old, new = read("P0_STEPS.csv"), read("REVIEW_OMISSIONS.csv")
    assert new.keys() == old.keys() and len(new) == 16
    for key, row in new.items():
        assert (row["pages"], row["move"]) == (old[key]["read_ids"], old[key]["move"])
        assert int(row["visible_matches"]) > 0 and int(row["source_matches"]) > 0
        if row["case"] == "FL10-r1":
            assert row["move"] == "1" and not row["shortened"]
    for field, number, total in [("pages", 14, 30), ("shortened", 4, 10)]:
        ids = [(case, n) for (case, _), r in new.items() for n in r[field].split()]
        assert len(ids) == total and len(set(ids)) == number
    assert len({(case, r["pages"]) for (case, _), r in new.items()}) == 12
    assert (
        len({(case, tuple(sorted(r["pages"].split()))) for (case, _), r in new.items()})
        == 11
    )
