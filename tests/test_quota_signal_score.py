from fractions import Fraction

import pytest

from scripts import quota_signal_score as score


@pytest.fixture(scope="module")
def doc():
    return score.verified()


def test_baseline(doc):
    modes = doc["results"]["modes"]
    assert len(doc["truth"]) == 42
    assert sum(bool(x["service"]) for x in doc["truth"].values()) == 21
    assert modes["top"]["summary"]["statuses"] == {"not_cpu": 21, "other": 21}
    assert modes["drop"]["summary"]["statuses"] == {
        "absent": 25,
        "tie": 10,
        "correct_target": 4,
        "not_cpu": 3,
    }
    assert modes["paired"]["summary"]["statuses"] == {
        "correct_target": 14,
        "absent": 28,
    }
    assert modes["adjacent"]["summary"]["statuses"] == {
        "correct_target": 10,
        "absent": 32,
    }


def test_cost_matched(doc):
    summary = doc["results"]["modes"]["paired"]["summary"]
    assert summary["count"] == {
        "eligible": 14,
        "known": 6,
        "missed": 1,
        "top_issued": 14,
        "top_hit": 0,
    }
    assert Fraction(summary["random"]) == 13 * Fraction(1, 15) + Fraction(1, 14)
    assert summary["times"] == [5, 6, 13]
    assert summary["periods"] == [34, 133.5, 268]
    assert summary["followed"] == 11
    assert summary["new_early_missed"] == ["FL08-r1"]


def test_example(doc):
    x = doc["results"]["modes"]["paired"]["rows"]
    assert x["FL08-r1"]["later_log"] == 6
    assert x["FL08-r1"]["time"] == 5 and x["FL08-r1"]["remaining"] == 12
    assert x["FL08-r2"]["status"] == "absent"
    assert x["FL08-r3"]["known"]
    assert doc["readback"]["id"] == "FL08-r1" and doc["readback"]["extras"] == [1, 1]
    assert doc["results"]["groups"]["FL08"]["later"]["B"]["early_cpu_missing"] == [
        "FL08-r1"
    ]
    assert doc["results"]["groups"]["FV08"]["later"]["B"]["early_cpu_missing"] == []
    assert set(doc["results"]["groups"]["FL08"]["missed"]) == {"FL08-r1", "FL08-r2"}


def test_prior_misses_stay_separate_from_failed_tickets(doc):
    truth = doc["truth"]
    paired = doc["results"]["modes"]["paired"]["rows"]
    assert (
        sum(
            truth[k]["pass"]
            for k, v in paired.items()
            if v["status"] == "correct_target"
        )
        == 5
    )
    for arm, unresolved in (("A", 10), ("B", 9)):
        cells = [
            r["later"][arm] for r in doc["results"]["groups"].values() if r["later"]
        ]
        assert sum(len(c["unresolved"]) for c in cells) == unresolved
        assert sum(len(c["early_cpu_missing"]) for c in cells) == 1


def test_hint_not_created_by_later_query(doc):
    key = "FL08-r1"
    data = score.source.verified()
    pred = score.signal.verified()
    service = doc["truth"][key]["service"]
    for t in (4, 5, 10):
        item = {**data[key], "queries": [[t, service]]}
        out = score.compare(
            {key: item}, {key: pred[key]}, {key: doc["truth"][key]}, "paired"
        )
        assert out[key]["later_log"] == (t if t >= 5 else None)


def test_staged_selection_matches(doc):
    observations = score.source.verified()
    assert (
        score.outcomes(observations, score.signal.replay(observations), doc["truth"])
        == doc["results"]
    )
