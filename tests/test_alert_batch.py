"""Offline tests for the alert coverage harness (scripts/alert_batch.py): no cluster, no model."""
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import alert_batch as ab  # noqa: E402

T0 = 1_765_249_200.0   # 2025-12-09T03:00:00Z


class Clock:
    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def am_alert(name, fp, start, ns="boutique", state="active"):
    return {"labels": {"alertname": name, "namespace": ns, "severity": "warning"}, "fingerprint": fp, "startsAt": start,
            "status": {"state": state}, "receivers": [{"name": "holmes-triage" if name.startswith("Boutique") else "null"}]}


def make_watch(clock, am, ruler, status):
    return ab.Watch(lambda: am["v"], lambda: ruler["v"], lambda: status["v"], clock)


def test_parse_ts():
    assert ab.parse_ts("2025-12-09T03:00:00Z") == T0
    assert ab.parse_ts("2025-12-09T03:00:00.298Z") == T0
    assert ab.parse_ts("2025-12-09T03:00:00.12345+00:00") == T0
    assert ab.parse_ts("0001-01-01T00:00:00Z") is None and ab.parse_ts(None) is None


def test_quiet_needs_no_alert_for_the_whole_window_and_an_idle_receiver():
    clock = Clock()
    am, ruler = {"v": [am_alert("Watchdog", "w", "2025-12-09T00:00:00Z", ns=None)]}, {"v": []}
    status = {"v": {"running": None, "last_end": None, "cooldown_s": 600}}
    w = make_watch(clock, am, ruler, status)
    w.poll_once()
    assert not w.quiet_for(330)[0]                     # quiet is counted from the first reading
    clock.t += 330
    w.poll_once()
    assert w.quiet_for(330) == (True, "")              # other alerts (Watchdog) do not count
    ruler["v"] = [{"labels": {"alertname": "BoutiqueSlowRequests", "namespace": "boutique"}, "state": "pending",
                   "activeAt": "2025-12-09T03:05:30Z", "value": "0.2"}]
    clock.t += 15
    w.poll_once()
    ruler["v"] = []
    clock.t += 300
    w.poll_once()
    ok, why = w.quiet_for(330)
    assert not ok and "quiet for 300s" in why          # a pending alert resets the window
    clock.t += 30
    status["v"] = {"running": "inc1", "last_end": None, "cooldown_s": 600}
    w.poll_once()
    assert "investigating" in w.quiet_for(330)[1]
    status["v"] = {"running": None, "last_end": ab.utc(clock.t - 100), "cooldown_s": 600}
    w.poll_once()
    assert "cooldown" in w.quiet_for(330)[1]
    clock.t += 500
    w.poll_once()
    assert w.quiet_for(330)[0]


def test_unreadable_alertmanager_counts_as_noisy():
    clock = Clock()
    status = {"v": {"running": None, "last_end": None, "cooldown_s": 0}}

    def broken():
        raise RuntimeError("connection refused")

    w = ab.Watch(broken, lambda: [], lambda: status["v"], clock)
    w.poll_once()
    clock.t += 1000
    w.poll_once()
    assert not w.quiet_for(330)[0] and w.errors


def test_wait_quiet_times_out():
    clock = Clock()
    am = {"v": [am_alert("BoutiqueSlowRequests", "b", "2025-12-09T02:59:00Z")]}
    w = make_watch(clock, am, {"v": []}, {"v": {"running": None, "cooldown_s": 0}})

    def sleep(s):
        clock.t += s

    with pytest.raises(TimeoutError, match="not quiet"):
        ab.wait_quiet(w, 330, 600, 15, sleep=sleep)
    am["v"] = []
    w2 = make_watch(clock, am, {"v": []}, {"v": {"running": None, "cooldown_s": 0}})
    assert ab.wait_quiet(w2, 330, 600, 15, sleep=sleep) == pytest.approx(330, abs=15)


def test_watch_log_and_summary():
    clock = Clock()
    am, ruler = {"v": []}, {"v": []}
    status = {"v": {"running": None, "last_incident": None, "today": 0, "alerts_seen": 0, "cooldown_s": 600}}
    w = make_watch(clock, am, ruler, status)
    w.poll_once()
    # fault at 03:00:00; SlowRequests pending at +4:30, firing at +5:30; a CPU alert of kube-prometheus at +6:00
    ruler["v"] = [{"labels": {"alertname": "BoutiqueSlowRequests", "namespace": "boutique"}, "state": "pending",
                   "activeAt": "2025-12-09T03:04:30Z", "value": "0.3"}]
    clock.t = T0 + 280
    w.poll_once()
    ruler["v"][0]["state"] = "firing"
    am["v"] = [am_alert("BoutiqueSlowRequests", "b1", "2025-12-09T03:05:30Z"),
               am_alert("CPUThrottlingHigh", "c1", "2025-12-09T03:06:00Z", state="suppressed")]
    clock.t = T0 + 340
    w.poll_once()
    status["v"] = {"running": None, "last_incident": "inc1", "today": 1, "alerts_seen": 1, "cooldown_s": 600}
    clock.t = T0 + 400
    w.poll_once()
    log = w.snapshot_log()
    assert len(log["alertmanager"]) == 2 and len(log["receiver_status"]) == 2
    assert log["ruler"][0]["pending_first"] and log["ruler"][0]["firing_first"]
    rec = {"times": {"begin": "2025-12-09T02:55:00Z", "fault": "2025-12-09T03:00:00Z", "hold_end": "2025-12-09T03:15:00Z"},
           **log, "receiver_events": [
               {"time": "2025-12-09T03:06:00Z", "event": "start", "incident": "inc1", "alerts": ["BoutiqueSlowRequests"]},
               {"time": "2025-12-09T03:09:00Z", "event": "skip", "reason": "cooldown after inc1", "alerts": ["BoutiqueCheckoutSlow"]}]}
    s = ab.summarize(rec)
    assert s["verdict"] == "triggered" and s["first_trigger_s"] == 360
    assert s["boutique_alerts"]["BoutiqueSlowRequests"] == {"episodes": 1, "pending_s": 270, "firing_s": 330}
    assert s["other_alerts_started"] == ["CPUThrottlingHigh"] and s["receiver_skips"][0]["at_s"] == 540


def test_summary_verdicts():
    times = {"begin": "2025-12-09T02:55:00Z", "fault": "2025-12-09T03:00:00Z", "hold_end": "2025-12-09T03:15:00Z"}
    assert ab.summarize({"times": times})["verdict"] == "no_alert"
    early = {"times": times, "receiver_events": [{"time": "2025-12-09T02:58:00Z", "event": "start", "incident": "x"}]}
    assert ab.summarize(early)["verdict"] == "before_fault_only"     # clean-slate noise fired before the fault
    late = {"times": times, "receiver_events": [{"time": "2025-12-09T03:20:00Z", "event": "start", "incident": "x"}]}
    assert ab.summarize(late)["verdict"] == "no_alert"               # after the hold ended (during reset)
    assert ab.summarize({"times": times, "error": "verify_healthy: x"})["verdict"] == "error"


def test_quiet_waits_for_the_receivers_incident_to_close():
    clock = Clock()
    status = {"v": {"running": None, "incident": "inc1", "closes_at": "2025-12-09T03:20:00Z", "quiet_s": 900}}
    w = make_watch(clock, {"v": []}, {"v": []}, status)
    w.poll_once()
    clock.t += 400
    w.poll_once()
    ok, why = w.quiet_for(330)
    assert not ok and "inc1 still open, closes at 2025-12-09T03:20:00Z" in why
    status["v"] = {"running": None, "incident": None, "last_end": ab.utc(clock.t - 10), "quiet_s": 900}
    w.poll_once()
    assert w.quiet_for(330) == (True, "")      # no cooldown after an investigation any more
