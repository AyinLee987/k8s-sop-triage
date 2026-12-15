"""Alert coverage (docs/ALERTING.md section 9, step 0): inject each scenario and record which alerts fire. No model.

  python scripts/alert_batch.py FL01 FL02 --tag cov1 [--hold 900]

Run it through scripts/Run-Laptop.ps1 -Action alertbatch, with the receiver in record-only mode
(scripts/Start-AlertTriage.ps1 -RecordOnly): the receiver then does everything an alert-triggered investigation does
except calling the agent, so its log shows which notifications would have started an investigation, and when.

Per scenario:
  1. quiet: no Boutique alert active in Alertmanager or pending/firing in Loki's ruler for --quiet seconds
     (Alertmanager's group_interval + 30 s: the previous incident's notification group is gone, so the next alert is
     sent after group_wait and not at the old group's next tick), and the receiver idle with no open incident
     (an incident closes --quiet seconds after its last alert resolved, 15 minutes by default; scripts/alert_receiver.py).
  2. the experiments' lifecycle (triage/lifecycle.py): verify healthy, precheck, clean slate + settle, inject, confirm.
  3. keep the fault --hold seconds from the confirm step on (default 900; an alert that needs longer counts as missing).
  4. what users saw over the hold (triage.remediate.observe, the alert rules' filter), CPU throttling and the snapshot
     with the key evidence (as scripts/validate_injection.py), reset, verify recovered.
  5. quiet again (the record shows when the alerts resolved).
A poller thread reads every --poll seconds, from step 2 to the end of step 5: all of Alertmanager's alerts (routed to
the receiver or not), the ruler's alerts (pending and firing) and the receiver's status. At the end the receiver's
events of the scenario are copied into the record.

Records: results/alert_batch/<tag>/<id>@<cluster>.json and one line per scenario in summary.jsonl.
An unavailable user sample has a null share_slow and a separate observation_error in the line.
It does not change whether an alert reached the receiver.
Test-pool scenarios are refused without --finalize: alert rules must not be tuned on the test set.
"""
from __future__ import annotations

import argparse
import calendar
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

OUT = REPO / "results" / "alert_batch"
AM_ALERTS = "/api/v1/namespaces/monitoring/services/kps-alertmanager:9093/proxy/api/v2/alerts"
RULER_ALERTS = "/api/v1/namespaces/monitoring/services/loki:3100/proxy/prometheus/api/v1/alerts"
KEEP_LABELS = ("alertname", "namespace", "severity", "service", "pod", "container", "deployment", "job")


def utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def parse_ts(s: str | None) -> float | None:
    """Alertmanager / Loki times (2026-12-09T01:52:18.298Z, fractions and offsets optional) -> epoch seconds."""
    if not s or s.startswith("0001-"):
        return None
    base = s[:19]
    try:
        return float(calendar.timegm(time.strptime(base, "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


def is_boutique(labels: dict) -> bool:
    return str(labels.get("alertname", "")).startswith("Boutique") and labels.get("namespace") == "boutique"


class Watch:
    """Polls Alertmanager, the ruler and the receiver. poll_once() is also used by the quiet check, so "quiet since"
    is known across scenarios."""

    def __init__(self, fetch_am: Callable[[], list], fetch_ruler: Callable[[], list], fetch_status: Callable[[], dict],
                 clock: Callable[[], float] = time.time):
        self.fetch_am, self.fetch_ruler, self.fetch_status, self.clock = fetch_am, fetch_ruler, fetch_status, clock
        self.lock = threading.Lock()
        self.last_noisy: float | None = None   # last time a Boutique alert was active, pending or firing
        self.first_poll: float | None = None   # quiet is counted from here until an alert is seen
        self.status: dict = {}
        self.reset_log()

    def reset_log(self) -> None:
        with self.lock:
            self.am: dict[str, dict] = {}
            self.ruler: dict[str, dict] = {}
            self.status_changes: list[dict] = []
            self.errors: list[str] = []
            self.polls = 0

    def poll_once(self) -> None:
        now = self.clock()
        noisy = False
        try:
            am = self.fetch_am()
        except Exception as exc:
            am, noisy = None, True   # unknown counts as noisy
            self._error(now, f"alertmanager: {exc}")
        try:
            ruler = self.fetch_ruler()
        except Exception as exc:
            ruler, noisy = None, True
            self._error(now, f"ruler: {exc}")
        try:
            status = self.fetch_status()
        except Exception as exc:
            status = None
            self._error(now, f"receiver: {exc}")
        with self.lock:
            self.polls += 1
            if self.first_poll is None and am is not None and ruler is not None:
                self.first_poll = now
            for a in am or []:
                labels = a.get("labels") or {}
                key = f"{a.get('fingerprint')}@{a.get('startsAt')}"
                e = self.am.setdefault(key, {"labels": {k: labels[k] for k in KEEP_LABELS if k in labels},
                                             "startsAt": a.get("startsAt"), "first_seen": utc(now),
                                             "receivers": sorted(r.get("name") for r in a.get("receivers") or [])})
                e.update(last_seen=utc(now), state=(a.get("status") or {}).get("state"))
                noisy |= is_boutique(labels)
            for a in ruler or []:
                labels = a.get("labels") or {}
                key = f"{labels.get('alertname')}@{a.get('activeAt')}"
                e = self.ruler.setdefault(key, {"alertname": labels.get("alertname"), "activeAt": a.get("activeAt"),
                                                "first_seen": utc(now)})
                e[f"{a.get('state')}_first"] = e.get(f"{a.get('state')}_first") or utc(now)
                e.update(last_seen=utc(now), last_state=a.get("state"), last_value=a.get("value"))
                noisy |= is_boutique(labels)
            if status is not None:
                brief = {k: status.get(k) for k in ("running", "last_incident", "today", "alerts_seen")}
                if not self.status_changes or {k: self.status_changes[-1].get(k) for k in brief} != brief:
                    self.status_changes.append({"time": utc(now), **brief})
                self.status = status
            if noisy:
                self.last_noisy = now

    def _error(self, now: float, msg: str) -> None:
        with self.lock:
            if len(self.errors) < 50:
                self.errors.append(f"{utc(now)} {msg[:200]}")

    def quiet_for(self, quiet_s: float) -> tuple[bool, str]:
        """(True, "") once no Boutique alert was seen for quiet_s and the receiver is idle with no open incident."""
        now = self.clock()
        with self.lock:
            last, st = (self.last_noisy if self.last_noisy is not None else self.first_poll), dict(self.status)
        if last is None:
            return False, "no reading yet"
        if now - last < quiet_s:
            return False, f"quiet for {now - last:.0f}s (need {quiet_s:.0f}s)"
        if not st:
            return False, "receiver status unknown"
        if st.get("running"):
            return False, f"receiver is investigating {st['running']}"
        if st.get("incident"):
            closes = f", closes at {st['closes_at']}" if st.get("closes_at") else ""
            return False, f"receiver incident {st['incident']} still open{closes}"
        end = parse_ts(st.get("last_end"))   # receivers from before the incident model (cooldown after an investigation)
        if end is not None and "cooldown_s" in st and now - end < float(st.get("cooldown_s") or 0):
            return False, f"receiver cooldown ({now - end:.0f}s of {st.get('cooldown_s')}s)"
        return True, ""

    def snapshot_log(self) -> dict:
        with self.lock:
            return {"alertmanager": list(self.am.values()), "ruler": list(self.ruler.values()),
                    "receiver_status": list(self.status_changes), "poll_errors": list(self.errors), "polls": self.polls}


def wait_quiet(watch: Watch, quiet_s: float, timeout_s: float, poll_s: float, sleep=time.sleep) -> float:
    """Polls until quiet; returns the seconds waited. Raises TimeoutError."""
    started = watch.clock()
    while True:
        watch.poll_once()
        ok, why = watch.quiet_for(quiet_s)
        if ok:
            return watch.clock() - started
        if watch.clock() - started >= timeout_s:
            raise TimeoutError(f"not quiet after {timeout_s:.0f}s: {why}")
        sleep(poll_s)


class Poller(threading.Thread):
    def __init__(self, watch: Watch, interval: float):
        super().__init__(daemon=True, name="alert-poller")
        self.watch, self.interval = watch, interval
        self.stop_ev = threading.Event()

    def run(self) -> None:
        while not self.stop_ev.is_set():
            self.watch.poll_once()
            self.stop_ev.wait(self.interval)

    def stop(self) -> None:
        self.stop_ev.set()
        self.join(timeout=60)


def summarize(rec: dict) -> dict:
    """Per Boutique alert: seconds from the fault to the ruler's pending and firing, and to resolution; what the receiver
    did; which other alerts started during the scenario."""
    t = {k: parse_ts(v) for k, v in (rec.get("times") or {}).items()}
    fault, begin = t.get("fault"), t.get("begin")
    rel = lambda ts: None if ts is None or fault is None else round(ts - fault)  # noqa: E731
    boutique: dict[str, dict] = {}
    for e in rec.get("ruler") or []:
        if not str(e.get("alertname", "")).startswith("Boutique"):
            continue
        b = boutique.setdefault(e["alertname"], {"episodes": 0})
        b["episodes"] += 1
        active = rel(parse_ts(e.get("activeAt")))
        firing = rel(parse_ts(e.get("firing_first")))
        if b.get("pending_s") is None or (active is not None and active < b["pending_s"]):
            b["pending_s"] = active
        if firing is not None and (b.get("firing_s") is None or firing < b["firing_s"]):
            b["firing_s"] = firing
    for e in rec.get("alertmanager") or []:
        name = (e.get("labels") or {}).get("alertname", "")
        if is_boutique(e.get("labels") or {}):
            b = boutique.setdefault(name, {"episodes": 0})
            start = rel(parse_ts(e.get("startsAt")))   # the ruler's firing time, exact
            if start is not None and (b.get("firing_s") is None or start < b["firing_s"]):
                b["firing_s"] = start
    events = rec.get("receiver_events") or []
    starts = [{"incident": e.get("incident"), "alerts": e.get("alerts"), "at_s": rel(parse_ts(e.get("time")))}
              for e in events if e.get("event") == "start"]
    skips = [{"reason": e.get("reason"), "alerts": e.get("alerts"), "at_s": rel(parse_ts(e.get("time")))}
             for e in events if e.get("event") == "skip"]
    others = sorted({(e.get("labels") or {}).get("alertname", "?") for e in rec.get("alertmanager") or []
                     if not is_boutique(e.get("labels") or {})
                     and (parse_ts(e.get("startsAt")) or 0) >= (begin or 0)})
    hold_end = t.get("hold_end")
    in_hold = [s for s in starts if s["at_s"] is not None and s["at_s"] >= 0 and (hold_end is None or s["at_s"] <= rel(hold_end))]
    if rec.get("error"):
        verdict = "error"
    elif in_hold:
        verdict = "triggered"
    elif any(s["at_s"] is not None and s["at_s"] < 0 for s in starts):
        verdict = "before_fault_only"
    else:
        verdict = "no_alert"
    return {"verdict": verdict, "first_trigger_s": in_hold[0]["at_s"] if in_hold else None,
            "boutique_alerts": boutique, "receiver_starts": starts, "receiver_skips": skips, "other_alerts_started": others}


def _observation_fields(obs: dict | None) -> dict:
    """Keep partial readings in the detail file only. A measured zero is still a valid share."""
    if not isinstance(obs, dict):
        obs = {}
    error = obs.get("observation_error")
    if error:
        known = ("invalid_request_complete", "frontend_logs_unavailable", "inconsistent_frontend_window")
        return {"share_slow": None, "observation_error": error if error in known else "observation_unavailable"}
    n, share = obs.get("requests"), obs.get("share_slow")
    if type(n) is not int or n <= 0 or type(share) not in (int, float) or not 0 <= share <= 1:
        return {"share_slow": None, "observation_error": "no_valid_sample"}
    return {"share_slow": share}


def kube_json(k, path: str):
    res = k.run(["get", "--raw", path], timeout=20)
    if not res.ok:
        raise RuntimeError(res.stderr.strip()[:200])
    return json.loads(res.stdout)


def http_json(url: str, timeout: float = 10):
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    from triage import remediate
    from triage.kube import KubectlRunner
    from triage.lifecycle import EnvironmentError_, StepLog, load_scenarios, make_lifecycle
    from triage.runner import cfg, load_dotenv, path_cfg
    from validate_injection import cadvisor, record_throttling, snapshot

    ap = argparse.ArgumentParser()
    ap.add_argument("ids", nargs="+")
    ap.add_argument("--tag", required=True)
    ap.add_argument("--hold", type=float, default=900, help="seconds the fault stays on after the confirm step began")
    ap.add_argument("--quiet", type=float, default=330, help="seconds without any Boutique alert before a scenario starts")
    ap.add_argument("--quiet-timeout", type=float, default=1800)
    ap.add_argument("--poll", type=float, default=15)
    ap.add_argument("--receiver", default="", help="default http://alert-triage-<cluster>:8080")
    ap.add_argument("--finalize", action="store_true", help="allow test-pool scenarios (only once the method is fixed)")
    args = ap.parse_args()
    load_dotenv()
    cluster = (cfg("ADMIN_CONTEXT") or "").removeprefix("kind-")
    receiver = (args.receiver or f"http://alert-triage-{cluster}:8080").rstrip("/")
    scenarios = {s["id"]: s for s in load_scenarios(split="all", source="all")}
    ids = [i for a in args.ids for i in ([k for k in scenarios if k.startswith(a[:-1])] if a.endswith("*") else [a])]
    unknown = [i for i in ids if i not in scenarios]
    if unknown:
        sys.exit(f"unknown scenarios {unknown}")
    test = [i for i in ids if scenarios[i].get("pool") == "test" or scenarios[i].get("split") == "holdout"]
    if test and not args.finalize:
        sys.exit(f"refusing test scenarios {test} without --finalize (alert rules must not be tuned on the test set)")
    not_boutique = [i for i in ids if scenarios[i].get("app") != "boutique"]
    if not_boutique:
        sys.exit(f"the alerts watch Online Boutique only: {not_boutique}")
    status = http_json(f"{receiver}/status")
    if not status.get("record_only"):
        sys.exit(f"the receiver at {receiver} is not in record-only mode: start it with Start-AlertTriage.ps1 -RecordOnly "
                 "(a real receiver would call the agent for every scenario)")
    admin = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=cfg("ADMIN_CONTEXT"))
    watch = Watch(lambda: kube_json(admin, AM_ALERTS), lambda: (kube_json(admin, RULER_ALERTS).get("data") or {}).get("alerts") or [],
                  lambda: http_json(f"{receiver}/status"))
    out = OUT / args.tag
    out.mkdir(parents=True, exist_ok=True)
    print(f"{len(ids)} scenarios on {cluster}, hold {args.hold:.0f}s, receiver {receiver} (record-only)", flush=True)
    for sid in ids:
        sc = scenarios[sid]
        lc = make_lifecycle(sc, admin, "boutique", cfg("LAB_K8S_DIR"))
        log = StepLog()
        rec: dict = {"scenario": sid, "cluster": cluster, "tag": args.tag, "hold_s": args.hold, "times": {},
                     "mechanism": sc.get("mechanism"), "answer_object": sc["answer"].get("object"),
                     "key_evidence": sc["answer"].get("key_evidence"), "confirmed": False}
        mark = lambda name: rec["times"].__setitem__(name, utc(time.time()))  # noqa: E731
        try:
            rec["quiet_wait_s"] = round(wait_quiet(watch, args.quiet, args.quiet_timeout, args.poll))
        except TimeoutError as exc:
            rec["error"] = str(exc)
            print(f"{sid}: {exc}; stopping", flush=True)
            (out / f"{sid}@{cluster}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            return 1
        watch.reset_log()
        poller = Poller(watch, args.poll)
        mark("begin")
        poller.start()
        injected = False
        stop = False
        try:
            lc.verify_healthy(log)
            lc.precheck(sc, log)
            injected = True
            mark("clean_slate")
            fault_since = lc.inject(sc, log)
            rec["times"]["fault"] = fault_since
            try:
                lc.confirm(sc, log)
                rec["confirmed"] = True
            except EnvironmentError_ as exc:
                rec["confirm_error"] = str(exc)
            rec["times"]["confirm"] = lc.confirm_since
            first = cadvisor(admin, lc.ns)
            first_c = cadvisor(admin, lc.ns, by_container=True)
            t_first = time.time()
            hold_until = parse_ts(lc.confirm_since) + args.hold
            while time.time() < hold_until:
                time.sleep(min(15.0, max(0.0, hold_until - time.time())))
            mark("hold_end")
            record_throttling(rec, first, cadvisor(admin, lc.ns), time.time() - t_first)
            record_throttling(rec, first_c, cadvisor(admin, lc.ns, by_container=True), time.time() - t_first,
                              by_container=True)
            rec["user_side"] = remediate.observe(lc, lc.confirm_since, min_seconds=0, max_seconds=0, span_from_since=True)
            rec["snapshot"] = snapshot(admin, lc.ns, None, ("app=frontend", "app=checkoutservice", "app=cartservice",
                                                           "app=productcatalogservice", "app=redis-cart", "app=paymentservice",
                                                           "app=emailservice", "app=currencyservice", "app=recommendationservice"))
            blob = json.dumps(rec["snapshot"], ensure_ascii=False)
            rec["key_evidence_seen"] = {e: (e in blob) for e in rec["key_evidence"] or []}
        except EnvironmentError_ as exc:
            rec["error"] = str(exc)
        finally:
            if injected:
                mark("reset")
                try:
                    lc.reset(sc, log)
                except EnvironmentError_ as exc:
                    rec["reset_error"] = str(exc)
                    stop = True
                mark("recovered")
            if not stop:
                try:
                    rec["resolve_wait_s"] = round(wait_quiet(watch, args.quiet, args.quiet_timeout, args.poll))
                except TimeoutError as exc:
                    rec["resolve_error"] = str(exc)
                    stop = True
            mark("end")
            poller.stop()
            rec.update(watch.snapshot_log())
            try:
                rec["receiver_events"] = http_json(f"{receiver}/events?since={rec['times']['begin']}")
            except Exception as exc:
                rec["receiver_events_error"] = str(exc)[:200]
            rec["steps"] = log.entries
            rec["summary"] = summarize(rec)
            (out / f"{sid}@{cluster}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            s = rec["summary"]
            line = {"scenario": sid, "cluster": cluster, "verdict": s["verdict"], "first_trigger_s": s["first_trigger_s"],
                    "alerts": {n: b.get("firing_s") for n, b in s["boutique_alerts"].items()},
                    **_observation_fields(rec.get("user_side")), "confirmed": rec["confirmed"],
                    "error": rec.get("error") or rec.get("reset_error") or rec.get("resolve_error")}
            with (out / "summary.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False) + "\n")
            print(json.dumps(line, ensure_ascii=False), flush=True)
        if stop:
            print("reset failed or the alerts did not clear; stopping so the next scenario does not start from a broken state")
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
