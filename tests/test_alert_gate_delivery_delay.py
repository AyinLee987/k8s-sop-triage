"""Synthetic webhook delays around the 15-minute quiet window in docs/ALERTING.md §8.

Here "fires again" means a fresh startsAt on the same clock as endsAt. Both
timestamps precede delivery. These cases make no assumption about clock skew.
"""

import pytest
from test_alert_receiver import Clock, alert, ar, receiver, resolved

END = ar.parse_ts("2026-12-09T12:00:00Z")


def _first_incident(*, running=False, others=()):
    clock = Clock(END - 90)
    gate = ar.Gate(quiet_s=900, daily_cap=30, clock=clock)
    first = alert(start=ar.utc(END - 120))
    decision, incident, _ = gate.offer([first, *others])
    assert decision == "start"
    if not running:
        clock.t += 30
        gate.finish(incident)
    return clock, gate, incident, resolved(first, ar.utc(END))


def _check_assignment(gate, fresh, first, expected):
    key = ar.alert_key(fresh)
    assert gate.firing == {key}
    if expected == "skip":
        assert gate.seen[key] == first and gate.today == 1
    else:
        assert gate.seen[key] != first and gate.today == 2


@pytest.mark.parametrize("gap, expected", [(899, "skip"), (900, "start")])
def test_refire_before_close_delivered_after_close(gap, expected):
    clock, gate, first, ended = _first_incident()
    clock.t = END + 30
    gate.offer([], [ended])
    assert gate.status()["closes_at"] == ar.utc(END + 900)

    # Same fingerprint, fresh episode. A group_wait alone can cross the boundary.
    again = alert(start=ar.utc(END + gap))
    clock.t = END + gap + 30
    assert gate.offer([again])[0] == expected
    _check_assignment(gate, again, first, expected)


@pytest.mark.parametrize("gap, expected", [(899, "skip"), (900, "start"), (1140, "start")])
def test_delayed_last_resolution_and_new_firing_in_one_snapshot(gap, expected):
    clock, gate, first, ended = _first_incident()
    fresh = alert("BoutiqueCheckoutSlow", "other", ar.utc(END + gap))
    clock.t = END + gap + 30
    assert gate.offer([fresh], [ended])[0] == expected
    _check_assignment(gate, fresh, first, expected)
    assert ar.alert_key(ended) in gate.resolved_keys


@pytest.mark.parametrize("still_open", ["running", "firing", "missing_resolution"])
def test_delayed_snapshot_must_not_split_an_open_incident(still_open):
    others = [alert(fp="live", start=ar.utc(END - 120))] if still_open == "firing" else []
    clock, gate, first, ended = _first_incident(running=still_open == "running", others=others)
    fresh = alert("BoutiqueCheckoutSlow", "other", ar.utc(END + 1140))
    clock.t = END + 1170
    # Without explicit resolution the absent alert is deemed resolved at delivery.
    resolutions = [] if still_open == "missing_resolution" else [ended]
    current = [*others, fresh]
    assert gate.offer(current, resolutions)[0] == "skip"
    assert gate.seen[ar.alert_key(fresh)] == first and gate.today == 1
    assert gate.firing == {ar.alert_key(a) for a in current}
    if still_open == "running":
        assert gate.running == first
    if still_open == "missing_resolution":
        assert gate.last_resolved == clock.t


@pytest.mark.parametrize("reverse", [False, True])
def test_earliest_new_episode_bridges_the_gap_for_the_whole_group(reverse):
    clock, gate, incident, ended = _first_incident()
    clock.t = END + 1200
    alerts = [alert(fp=fp, start=ar.utc(END + gap)) for fp, gap in (("early", 899), ("late", 1100))]
    if reverse:
        alerts.reverse()
    assert gate.offer(alerts, [ended])[0] == "skip"
    assert gate.today == 1 and gate.incident == incident
    assert gate.firing == {ar.alert_key(a) for a in alerts}


@pytest.mark.parametrize("start", ["", "invalid", ar.utc(END - 1), ar.utc(END + 2000)])
@pytest.mark.parametrize("mixed", [True, False])
def test_unreliable_gap_preserves_delivery_rule(start, mixed):
    clock, gate, incident, ended = _first_incident()
    if not mixed:
        clock.t = END + 30
        gate.offer([], [ended])
    clock.t = END + 1200
    fresh = alert(fp="next", start=start)
    expected = "skip" if mixed else "start"
    assert gate.offer([fresh], [ended] if mixed else [])[0] == expected
    _check_assignment(gate, fresh, incident, expected)


@pytest.mark.parametrize("bad_end", ["", "invalid", ar.utc(END - 500), ar.utc(END + 86400)])
def test_unreliable_resolution_uses_delivery_time(bad_end):
    clock, gate, _, ended = _first_incident()
    clock.t = END + 30
    gate.offer([], [{**ended, "endsAt": bad_end}])
    assert gate.last_resolved == clock.t
    assert gate.status()["closes_at"] == ar.utc(clock.t + 900)


@pytest.mark.parametrize("cap", [1, 2])
def test_mixed_transition_persists_recovery_even_when_cap_blocks_start(tmp_path, cap):
    clock = Clock(END - 90)
    rx = receiver(tmp_path, clock, cap=cap, quiet=900)
    first = alert(start=ar.utc(END - 120))
    assert rx.handle({"alerts": [first]}, inline=True)[0] == "start"
    next_alert = alert(start=ar.utc(END + 900))
    clock.t = END + 930
    decision, info = rx.handle({"alerts": [next_alert, resolved(first, ar.utc(END))]}, inline=True)
    restored = receiver(tmp_path, clock, cap=cap, quiet=900)
    assert restored.gate.status() == rx.gate.status()
    assert ar.alert_key(first) in restored.gate.resolved_keys
    assert restored.gate.today == cap
    if cap == 1:
        assert decision == "skip" and "daily cap" in info
        assert not restored.gate.firing and restored.gate.last_resolved == END
        assert ar.alert_key(next_alert) not in restored.gate.seen
        clock.t += 86400
        assert restored.handle({"alerts": [next_alert]}, inline=True)[0] == "start"
        assert restored.gate.today == 1
    else:
        assert decision == "start" and restored.gate.firing == {ar.alert_key(next_alert)}
        assert restored.gate.last_resolved is None
        assert restored.handle({"alerts": [next_alert]}, inline=True)[0] == "skip"
