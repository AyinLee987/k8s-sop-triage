import pytest

from scripts import status_choices as c


def test_recompute_without_source_files():
    doc = c.verified()
    assert len(doc["choices"]) == 30
    for old in c.a.s.verified().values():
        assert old["status"] is not None
        assert len(old["status"]) == 2
    for idx, row in enumerate(doc["audit"]["counts"]):
        histogram = dict(doc["audit"]["histograms"][idx])
        assert sum(histogram.values()) == row["n"] - row["unknown"]
        assert row["retained"] <= row["eligible_errors"] <= row["explicit"]


def test_extraction_validation_rejects_unmatched_missing_counts():
    saved = c.a.verified()["u001"]
    saved["tools"]["counts"][0]["missing"] += 1
    with pytest.raises(ValueError):
        c.a.crosscheck(saved, c.a.s.verified()["u001"])


def test_disagreement_in_visible_but_not_total_counts():
    entry = c.a.verified()["u001"]
    entry["tools"]["B"][0][4] += 1
    summary = c.summarize({"u001": entry})
    assert summary["changed"]["display"] == 1
