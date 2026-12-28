import csv
import json

import pytest

from scripts import caller_selection as q


def test_reproduce_both_archives_without_collapsing_cases():
    head, *rows = q.report()
    with (q.SOURCE.parents[2] / "docs/CALLER_SELECTION.csv").open(
        encoding="utf8", newline=""
    ) as f:
        assert list(csv.reader(f)) == [
            list(head),
            *(list(map(str, row)) for row in rows),
        ]
    assert len(rows) == 42
    for row in rows:
        rec = dict(zip(head, row, strict=True))
        assert (
            sum(rec[k] for k in ("matched", "other_page", "this_product", "remaining"))
            == rec["returned"]
        )
        assert rec["export_loss"] == int(
            rec["export"] == "partial" and rec["page"] == "detail_error"
        )
        if not rec["available_source"]:
            assert rec["filter_loss"] == "" and rec["returned"] == 0
            continue
        assert rec["filter_loss"] == 0 and rec["matched"] == rec["accepted"]
        assert rec["this_product"] == 1
        if rec["scope"].startswith("branch"):
            assert rec["other_page"] == 0
        if rec["scope"] == "branch_methods":
            assert rec["remaining"] == 0


def test_actual_branch_filter_does_not_read_ticket_method_list():
    capture = json.loads(q.SOURCE.read_text(encoding="utf8"))[0]
    rows = {row["id"]: row for batch in capture["batches"] for row in batch}
    parent = capture["tickets"][0]["parent"]
    assert len(q.select(rows, "all")) == len(q.select(rows, "frontend")) == 31
    assert len(q.select(rows, "methods")) == 16
    assert len(q.select(rows, "branch", parent)) == 12
    assert len(q.select(rows, "branch_methods", parent)) == 7
    with pytest.raises(ValueError, match="unique"):
        q.select(rows, "branch")
    with pytest.raises(ValueError, match="unknown"):
        q.select(rows, "bad")
