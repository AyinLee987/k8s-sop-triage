"""The operator sees only counters, never the target or intervention plan."""

import pytest

from scripts import probe_candidates as p


def obs(service, n, s):
    return {
        "service": service,
        "status": "ok",
        "success": n,
        "slow": s,
        "failed": 0,
        "unknown": 0,
    }


def test_deleting_one_fast_probe_creates_two_candidates():
    rows = [obs("A", 7, 5), obs("B", 8, 8)]
    rec = p.inspect({"id": "1", "rows": rows, "target": "B"})
    assert rec["variants"] == {"fast": 1, "slow": 2}
    assert rec["candidates"] == {"failed": [], "slow": ["B"], "guarded": ["B"]}
    (change,) = rec["changes"]
    assert change["removed"] == "fast"
    assert change["delta"] == {
        "slow": {
            "after": ["A", "B"],
            "added_wrong": ["A"],
            "lost_target": False,
            "lost_unique": True,
            "new_multiple": True,
            "lost_multiple": False,
        }
    }
    assert rows[0]["success"] == 7


def test_drop_below_sample_size_is_recorded_even_without_right_answer():
    result = p.group(
        [{"id": "one", "target": None, "rows": [obs("A", 4, 0), obs("B", 4, 4)]}]
    )
    assert result["variants"] == result["short"] == 2
    assert result["scores"]["guarded"]["control"]["extra"] == 1
    assert result["scores"]["guarded"]["deletions"]["changed"] == 1
    assert result["scores"]["guarded"]["deletions"]["lost_target"] == 0
    assert result["scores"]["failed"]["deletions"]["changed"] == 0


def test_guard_can_lose_a_true_candidate_on_full_data():
    rec = p.inspect({"id": "x", "target": "X", "rows": [obs("X", 5, 4)]})
    assert rec["candidates"] == {"failed": [], "slow": ["X"], "guarded": []}
    fast, slow = rec["changes"]
    assert fast["delta"]["guarded"]["after"] == ["X"]
    assert slow["delta"]["slow"]["lost_target"]
    assert not slow["short"]


def test_missing_and_duplicate_containers_are_not_extra_healthy_services():
    rows = [
        obs("A", 3, 3),
        {"service": "B", "status": "no_probe"},
        {"service": "A", "status": "failed", "failed": 2},
        obs("A", 12, 12),
        {"service": "B", "status": "container_changed", "failed": 3},
    ]
    rec = p.inspect({"id": "x", "target": "A", "rows": rows})
    assert rec["unavailable"] == {
        "short": 1,
        "no_probe": 1,
        "failed": 1,
        "container_changed": 1,
    }
    assert all(x == ["A"] for x in rec["candidates"].values())
    assert rec["variants"] == {"slow": 1}


@pytest.mark.parametrize(
    "change",
    [{"unknown": 1}, {"failed": 1}, {"success": True}, {"slow": -1}, {"slow": 15}],
)
def test_reject_an_inconsistent_valid_row(change):
    with pytest.raises(ValueError):
        p.choose([{**obs("A", 6, 5), **change}], "guarded")


def test_no_new_slow_services_if_a_failure_already_triggers():
    for n in range(4, 41):
        for s in range(n + 1):
            r = {**obs("A", n, s), "status": "failed", "failed": 1}
            assert all(p.choose([r], k) == ["A"] for k in p.RULES)


def test_one_fast_deletion_cannot_produce_a_new_guarded_pick_from_below_80():
    for n in range(5, 51):
        for s in range(n):
            if p.choose([obs("A", n, s)], "slow"):
                continue
            assert p.choose([obs("A", n - 1, s)], "guarded") == []


def test_public_ticket_controls_keep_uninstrumented_rows():
    t = p.tickets(p.archive.check())
    assert t["readable"] == 55 and t["unavailable"] == {"no_probe": 25}
    assert t["scores"]["failed"]["intervention"]["silent"] == 3
    assert t["scores"]["guarded"]["control"]["silent"] == 2
    assert t["scores"]["slow"]["intervention"]["right_only"] == 3
    assert t["variants"] == 55 and not t["short"]
    assert set(t["sol_C"].values()) == {"对"}


def test_replay_all_sources_without_treating_repeated_paths_as_new_cases():
    d = p.check()
    for k, n in (("checkout100", 6), ("checkout25", 10)):
        g = d[k]
        assert g["readable"] == 132
        assert not any(c["changes"] for c in g["cases"])
        for policy in ("slow", "guarded"):
            ratings = g["scores"][policy]
            assert ratings["intervention"]["right_only"] == n
            assert ratings["control"]["silent"] == 12
    assert d["checkout25"]["variants"] == 134
    assert d["currency1"]["variants"] == 10
    assert d["currency2"]["variants"] == 11
    assert d["currency2"]["scores"]["guarded"]["deletions"]["changed"] == 0
    assert d["currency2"]["scores"]["slow"]["deletions"]["added_wrong"] == 1
    assert all(v["short"] == 0 for v in d.values())
