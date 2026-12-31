"""R404. Cross-check the two numerical cases using a two-point distribution."""

from math import inf, nextafter, sqrt

import pytest

from scripts import scale_check_result as r


def test_closed_form_resolution():
    items = r.t.verified()
    for k, n in [("q015", 51), ("q060", 71)]:
        for w in ("60", "180", "600"):
            flags = [x for x in items[k][w]["flags"] if x["constant"]]
            assert len(flags) == 1
            value = flags[0]
            assert value["name"] == "emailservice_latency"
            assert nextafter(value["low"], inf) == value["high"]
            p = n / 600
            sd = (value["high"] - value["low"]) * sqrt(p * (1 - p))
            assert value["centered_sd"] == pytest.approx(sd, rel=1e-11, abs=0)
            assert value["ranks"]["base"] == value["ranks"]["shift"] == 1
            assert value["ranks"]["floor"] == (
                4 if k == "q060" else {"60": 38, "180": 45, "600": 44}[w]
            )


def test_only_one_ranked_leader_fixed():
    d = r.verified()
    assert not d["passed"]
    for w, expected in zip(("60", "180", "600"), (73, 75, 73), strict=True):
        observed = d["observed"][w]
        assert (
            observed["constant"]
            == observed["bounded"]
            == observed["adjacent"]
            == {"n": 2, "cases": ["q015", "q060"]}
        )
        assert not observed["rank_differences"]["shift"]
        for a, result in d["windows"][w].items():
            assert result["coverage"]["hit"] == 90
            assert result["without_two"]["top"]["net"] == 0
            better = a in ("floor", "drop")
            assert result["top"]["hit"] == expected + better
            assert result["top"]["gain"] == (["q015"] if better else [])
            assert not result["top"]["loss"]


def test_tamper(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
