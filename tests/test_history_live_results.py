import pytest

from scripts import history_live_cut as cut
from scripts import history_live_score as score


def test_offsets():
    for beginning, word in [
        ("2026-01-01T10:00:00Z", "10:02:45.9"),
        ("2026-01-01T23:59:00Z", "00:01:45.9"),
    ]:
        assert cut.cut_offset(beginning, f"截至 {word} UTC") == 165900000000
    with pytest.raises(ValueError):
        cut.cut_offset("2026-01-01T23:59:00Z", "00:00:01.1 UTC and 00:00:02.1 UTC")


def test_published_results():
    data = score.h.get(score.ROOT / "HISTORY_LIVE.json")
    summary = score.summarize(data["sessions"])
    assert summary["edits"] == 0 and summary["timeout"] == ["003"]
    assert score.t.identities()["003"] == ["FV08", score.h.EXECUTOR]
    for read in summary["reads"]:
        for method in score.ARMS:
            for kind in ("vs_original", "strict"):
                row = read[kind][method]
                assert row["n"] == 4 and row["base"] == row["now"] == 3
                assert not any(row[k] for k in ("gain", "loss", "missing"))
    assert data["close"] == {
        "recovered": 2,
        "temporary_nodes": 0,
        "original_unchanged": 15,
    }
    assert set(data["observations"]) == set(score.t.CASES)
    for c, d in data["observations"].items():
        assert d["wait"] >= 600 and d["identical"] == d["shared"]
        assert d["frontend"]["alignment"]["status"] == "matched_prefix"
        for stats in d["workers"].values():
            assert (
                stats["calls"]
                == stats["complete"] + stats["failed"] + stats["filtered"]
                <= 32
            )
            assert stats["exact_frontend_at"]
        current = d["frontend"]["sample"]
        if c == "FV01":
            assert current["requests"] == 453 and current["slow_180ms"] == 177
            assert d["frontend"]["before"]["signals"]["catalog_error"]["http_5xx"] == 10
            assert current["signals"]["catalog_error"]["linked"] == 0
        else:
            assert (
                d["nominal"]["requests"] == 468
                and current["requests"] == 466
                and current["slow_180ms"] == 3
            )
            assert current["signals"]["ad_refused"]["http_200"] == 264
            assert current["signals"]["ad_refused"]["slow_180ms"] == 0
            assert current["signals"]["ad_timeout"]["linked"] == 0
