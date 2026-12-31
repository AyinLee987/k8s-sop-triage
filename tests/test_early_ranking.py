"""R402. Validate actual retained counts and arithmetic without a network read."""

import pytest

from scripts import early_ranking as r


@pytest.fixture(scope="module")
def items():
    return r.verified()


def test_gaps_from_two_displayed_scores(items):
    assert len(items) == 90
    for case in items.values():
        for row in case.values():
            for p in row["trace"].values():
                if p["reason"] == "empty":
                    continue
                b = p["runner"]
                expected = None
                if p["pick"] and b and b[0] > 0 and p["best"] > 0:
                    expected = 1 - b[0] / p["best"]
                if expected is None:
                    assert p["second"] is None
                else:
                    assert p["second"] == pytest.approx(expected, abs=1e-12)


def test_recalculate_completed_span_leaders(items):
    for case in items.values():
        prev = 0
        for w in ("60", "180", "600"):
            row = case[w]
            assert row["spans"][0] == case["60"]["spans"][0]
            assert row["spans"][1] >= prev
            assert row["into_after"] <= row["spans"][1]
            prev = row["spans"][1]
            for arm in ("end_known", "start_known", "end_p90"):
                p = row["trace"][arm]
                if p["reason"] == "empty" or not all(p["requests"]):
                    continue
                x, y = p["known"]
                a, b = p["errors"]
                ratio = p["p90"][1] / max(p["p90"][0], 0.001)
                use_status = x and y and arm != "end_p90"
                expected = ratio + (10 * (b / y - a / x) if use_status else 0)
                assert p["best"] == round(expected, 2)
                assert p["fallback"] == (not (x and y) and arm != "end_p90")


def test_source_digest_is_pinned(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
