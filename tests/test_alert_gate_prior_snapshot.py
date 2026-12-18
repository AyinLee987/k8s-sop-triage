"""An old incident's missing alert can arrive after another incident starts."""

import pytest
from test_alert_receiver import Clock, alert, ar, receiver, resolved


def _two_incidents(folder):
    clock = Clock(ar.parse_ts("2026-12-09T12:00:00Z"))
    rx = receiver(folder, clock, quiet=900)
    old = alert(fp="a", start=ar.utc(clock.t - 10))
    peer = alert(fp="d", start=ar.utc(clock.t - 5))
    decision, first = rx.handle({"alerts": [old, peer]}, inline=True)
    assert decision == "start"

    clock.t += 300
    # D resolves explicitly. A is absent, so its recovery is inferred at delivery.
    rx.handle({"alerts": [resolved(peer, ar.utc(clock.t - 20))]}, inline=True)
    assert not rx.gate.firing and rx.gate.last_resolved == clock.t
    assert ar.alert_key(old) not in rx.gate.resolved_keys
    late_end = resolved(old, ar.utc(clock.t - 30))

    clock.t += 930
    live = alert(fp="b", start=ar.utc(clock.t - 10))
    decision, second = rx.handle({"alerts": [live]}, inline=True)
    assert decision == "start" and second != first
    return clock, first, second, old, late_end, live


@pytest.mark.parametrize("delivery", ["none", "firing", "first_resolution"])
def test_prior_snapshot_cannot_retire_live_alert_across_restart(tmp_path, delivery):
    clock, first, second, old, late_end, live = _two_incidents(tmp_path)
    clock.t += 300
    rx = receiver(tmp_path, clock, quiet=900)
    if delivery != "none":
        stale = old if delivery == "firing" else late_end
        assert rx.handle({"alerts": [stale]}, inline=True)[0] == "skip"

    # Wait past the quiet interval a mistaken recovery would have started.
    clock.t += 1170
    resumed = receiver(tmp_path, clock, quiet=900)
    before = resumed.gate.status()
    fresh = alert(fp="c", start=ar.utc(clock.t - 10))
    assert resumed.handle({"alerts": [live, fresh]}, inline=True)[0] == "skip"
    assert before == rx.gate.status()
    assert rx.gate.firing == {ar.alert_key(live)} and rx.gate.last_resolved is None
    assert before["incident"] == second
    assert resumed.gate.seen[ar.alert_key(old)] == first
    if delivery == "first_resolution":
        assert ar.alert_key(old) in resumed.gate.resolved_keys
    assert resumed.gate.seen[ar.alert_key(fresh)] == second
    assert resumed.gate.firing == {ar.alert_key(live), ar.alert_key(fresh)}
    assert resumed.gate.today == 2


@pytest.mark.parametrize("delivery", ["firing", "first_resolution"])
def test_prior_alert_cannot_mask_current_recovery_or_block_a_new_episode(tmp_path, delivery):
    clock, first, second, old, late_end, live = _two_incidents(tmp_path)
    clock.t += 300
    rx = receiver(tmp_path, clock, quiet=900)
    # A stale key alongside B's real resolution must not discard the whole group.
    stale = old if delivery == "firing" else late_end
    ended = resolved(live, ar.utc(clock.t - 20))
    assert rx.handle({"alerts": [stale, ended]}, inline=True)[0] == "skip"
    assert not rx.gate.firing and rx.gate.last_resolved == clock.t - 20

    clock.t += 930
    rx = receiver(tmp_path, clock, quiet=900)
    again = alert(fp="a", start=ar.utc(clock.t - 10))
    decision, third = rx.handle({"alerts": [again]}, inline=True)
    assert decision == "start" and third not in (first, second)
    assert rx.gate.seen[ar.alert_key(old)] == first
    assert rx.gate.seen[ar.alert_key(again)] == third
    assert rx.gate.today == 3


def test_legacy_first_resolution_of_old_missing_key_has_no_current_snapshot():
    clock = Clock()

    def row(offset, kind, incident, keys, firing):
        return {"time": ar.utc(clock.t + offset), "event": kind, "incident": incident,
                "keys": keys, "firing": firing}

    rows = [
        row(0, "start", "one", ["a", "d"], ["a", "d"]),
        row(300, "resolved", None, ["d"], []),
        row(1230, "start", "two", ["b"], ["b"]),
        row(1530, "resolved", None, ["a", "d"], []),
    ]
    gate = ar.Gate(900, 3, clock)
    gate.restore(rows)
    assert gate.firing == {"b"} and gate.last_resolved is None
    assert gate.resolved_keys == {"a", "d"}
    assert gate.today == 2


def test_prior_signal_does_not_hide_live_conflict_or_new_attachment(tmp_path):
    clock, _, second, old, late_end, live = _two_incidents(tmp_path)
    clock.t += 30
    rx = receiver(tmp_path, clock, quiet=900)
    with pytest.raises(ValueError, match="conflicting states"):
        rx.handle({"alerts": [old, late_end]}, inline=True)
    assert rx.gate.firing == {ar.alert_key(live)} and ar.alert_key(old) not in rx.gate.resolved_keys
    again = alert(fp="a", start=ar.utc(clock.t - 10))
    assert rx.handle({"alerts": [live, again, late_end]}, inline=True)[0] == "skip"
    rx = receiver(tmp_path, clock, quiet=900)
    assert rx.gate.firing == {ar.alert_key(live), ar.alert_key(again)}
    assert rx.gate.seen[ar.alert_key(again)] == second
    assert ar.alert_key(old) in rx.gate.resolved_keys
    assert rx.gate.today == 2
