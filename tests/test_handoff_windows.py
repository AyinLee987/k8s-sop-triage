"""R403. Verify cumulative full displays against all earlier ranking summaries."""

import pytest

from scripts import handoff_windows as r


def test_error_rates_and_no_status():
    a = [11, 1, 2, 8, 2]
    b = [20, 2, 4, 10, 5]
    assert r.delta(a, b) == 4.5
    assert r.delta(a, [20, 2, 4, 0, 0]) == 2
    assert r.delta(None, b) == 0


def test_all_pages():
    d = r.verified()
    old = r.t.verified()
    assert len(d["pages"]) == 90
    for k, pages in d["pages"].items():
        for w, p in pages.items():
            assert p.keys() == {"samples", "metrics", "trace"}
            names = d["services"]
            metrics = [
                (v.split("_")[0].replace("-db", ""), score) for v, score in p["metrics"]
            ]
            summary = r.t.base.summarize(
                [(name if name in names else None, x) for name, x in metrics]
            )
            for field in ("second", "best", "ties", "pick", "reason"):
                assert summary[field] == old[k][w]["metric"][field]
            assert len({(v[0], v[1]) for v in p["trace"]}) == len(p["trace"])


def test_bad_digest(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
