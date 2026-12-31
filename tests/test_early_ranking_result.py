"""R402. Compare all suggestions to a second implementation of the decision."""

import pytest

from scripts import early_ranking_result as r


@pytest.fixture(scope="module")
def packet():
    return r.verified(), r.t.verified(), r.prior.verified()["labels"]


def test_match_independent_counters(packet):
    d, items, labels = packet
    for w, arms in d["windows"].items():
        for arm, summary in arms.items():
            wins = []
            costs = []
            switches = []
            hit = 0
            for k in sorted(items):
                item = items[k][w]
                x, y = item["metric"], item["trace"][arm]
                a, b = x["pick"], y["pick"]
                choose_b = (
                    a and b and a != b and (y["second"] or 0) > (x["second"] or 0) > 0
                )
                truth = labels[k]["service"]
                hit += truth == (b if choose_b else a)
                if choose_b:
                    switches.append(k)
                    if b == truth:
                        wins.append(k)
                    if a == truth:
                        costs.append(k)
            assert summary["switch"] == switches
            assert summary["combined"] == hit
            assert summary["gain"] == wins
            assert summary["loss"] == costs
            assert summary["net"] == summary["combined"] - summary["metric"]


def test_old_data(packet):
    d, items, _ = packet
    saved = r.t.base.verified()
    for k, v in items.items():
        x = v["600"]["trace"]["start_old"]
        assert {field: x[field] for field in saved[k]["top"]} == saved[k]["top"]
    assert not d["legacy_changed"]


def test_the_extra_win_is_not_available_at_three_minutes(packet):
    d, _, _ = packet
    assert not d["passed"]
    for w, old, new, plus, minus in [
        ("60", 73, 74, ["q051", "q090"], ["q025"]),
        ("180", 75, 75, ["q068"], ["q064"]),
        ("600", 73, 76, ["q068", "q082", "q090"], []),
    ]:
        arms = d["windows"][w]
        for trial in arms.values():
            assert [trial[k] for k in ("metric", "combined", "gain", "loss")] == [
                old,
                new,
                plus,
                minus,
            ]
            assert trial["switch"] == arms["end_known"]["switch"]
    assert d["sensitivity"]["without_three"]["180"]["net"] == -1
    assert d["sensitivity"]["without_loss"]["180"]["switch"] == []
    assert len(d["common"]["end_known"]["ids"]) == 14


def test_page_from_frozen_records():
    assert r.render() == r.t.DOC.with_suffix(".html").read_text(encoding="utf8")


def test_reject_changes(monkeypatch):
    monkeypatch.setattr(r, "DIGEST", "0" * 64)
    with pytest.raises(ValueError):
        r.verified()
