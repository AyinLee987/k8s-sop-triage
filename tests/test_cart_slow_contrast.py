"""Check the threshold flip, the complete replies, and the blinded handoff."""

import json

import pytest
from test_log_rotation_repro import _api

from scripts import cart_slow_contrast as experiment
from scripts import log_rotation_repro as source


def test_each_route_can_cross_independently_on_the_same_visible_evidence():
    calls = []
    result, packet = experiment.compare(_api(calls))
    assert len(calls) == 20
    assert result["same_four_results"] and result["retained_get_in_later_read"] == 641
    for tag, n, m in (("base", 0, 0), ("get", 37, 0), ("post", 0, 34)):
        world = result["worlds"][tag]
        assert world["GET"] == {"requests": 419, "slow": n, "above": bool(n)}
        assert world["POST"] == {"requests": 222, "slow": m, "above": bool(m)}
        assert world["all"] == {"requests": 641, "slow": n + m, "above": bool(n + m)}
    assert packet.startswith(experiment.TASK)
    assert all(packet.count(f"#{n} fetch_pod_logs") == 1 for n in range(1, 5))
    assert experiment.REVIEW not in packet and experiment.HANDOFF not in packet
    assert all(x not in packet for x in ("structured_get", "same_four_results", 'requests":', "retained_get"))
    # Every condition reads a single immutable snapshot for all four calls and the shared-input control.
    for start in (0, 5, 10):
        assert len({wire for _, wire in calls[start : start + 5]}) == 1


@pytest.mark.parametrize("method,n,before,after", [("GET", 37, 150, 190), ("POST", 34, 1, 1000)])
def test_only_unshown_durations_differ(method, n, before, after):
    snapshot = source._snapshots()[0]
    updated = experiment._change(snapshot, method, n, before, after)
    changed = 0
    for old, new in zip(snapshot.wire.splitlines(), updated.wire.splitlines(), strict=True):
        if old == new:
            continue
        old_header, old_time, left = old.split(" ", 2)
        header, stamp, right = new.split(" ", 2)
        assert (old_header, old_time) == (header, stamp)
        original = json.loads(left)
        assert original["http.req.method"] == method and original["http.resp.took_ms"] == before
        assert json.loads(right) == {**original, "http.resp.took_ms": after}
        changed += 1
    assert changed == n


@pytest.mark.parametrize("index", [6, 12, 19])
def test_any_reply_field_can_break_indistinguishability(index):
    def damage(result, i):
        if i == index:
            result.return_code = 1

    with pytest.raises(ValueError):
        experiment.compare(_api([], damage))


def test_reject_changes_covering_the_latest_witness():
    with pytest.raises(ValueError):
        experiment._change(source._snapshots()[0], "GET", 85, 150, 190)
