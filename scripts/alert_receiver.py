"""Receive Alertmanager webhooks and start one HolmesGPT investigation per incident (docs/ALERTING.md section 8).

  python scripts/alert_receiver.py --cluster sop-lab-3 --holmes-url http://alert-triage-holmes-sop-lab-3:5050 --out /out

Runs in the alert-triage-<cluster> container (scripts/Start-AlertTriage.ps1). Alertmanager posts every notification of
the route "holmes-triage" (monitoring/kps-values.yaml: the Online Boutique user-side alerts) to POST /alertmanager.

  1. Only firing Boutique* alerts of namespace boutique count.
  2. One incident, one investigation (docs/INCIDENTS_AND_AGENTS.md section 1). An alert is known by its fingerprint
     and start time. The first alert not seen before opens an incident and starts its investigation (if fewer than
     --daily-cap ran today, UTC). The incident stays open while any of its alerts is firing, and until --quiet seconds
     after the last of them resolved (Alertmanager's endsAt). A new alert while it is open - including the same alert
     firing again after a short gap - is attached to it and starts nothing; so is any alert while an investigation
     runs. Each notification carries the whole state of its Alertmanager group, so an alert of the incident that is
     no longer in it as firing counts as resolved.
  3. The investigation: what users saw in the last 150 s, from the frontend's logs with the read-only account
     (triage.remediate.observe, as the fourth bank measures it before its question); the fourth bank's prompt with
     the alerts in place of the user's complaint; POST to HolmesGPT's /api/chat with holmes/prompts/system-v3.md as
     additional_system_prompt.
  4. Records: <out>/<time>-<alerts>/incident.json (everything, including the agent's tool calls) and report.md (for
     people); one line per event in <out>/events.jsonl. The state (alerts seen, the open incident and which of its
     alerts fire, today's count) is rebuilt from events.jsonl on start, so a restart does not investigate the same
     alert twice.

GET /healthz answers ok; GET /status shows the running investigation and the counters; GET /events?since=<UTC time>
returns the events from then on (scripts/alert_batch.py reads them).

--record-only (alert coverage, docs/ALERTING.md section 9): everything above except calling the agent. The incident
record holds the alerts, what users saw and the prompt the agent would have been given; no model is called.
"""
from __future__ import annotations

import argparse
import calendar
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlparse

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from triage import remediate  # noqa: E402
from triage.kube import KubectlRunner  # noqa: E402

NS = "boutique"
OBSERVE_SECONDS = 150
# Blended DeepSeek price of the fourth bank's runs (DeepSeek console, 2026-11-25): 23.37M tokens ~ 4.9 yuan,
# 37.41M ~ 7.9 yuan. An estimate for the report; the console is the reference.
CNY_PER_M_TOKENS = 0.21


def utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def boutique_alerts(payload: dict) -> list[dict]:
    """The notification's Boutique* alerts of namespace boutique, firing or resolved."""
    out = []
    for a in payload.get("alerts") or []:
        labels = a.get("labels") or {}
        if str(labels.get("alertname", "")).startswith("Boutique") and labels.get("namespace") == NS:
            out.append(a)
    return out


def firing_boutique_alerts(payload: dict) -> list[dict]:
    return [a for a in boutique_alerts(payload) if a.get("status") == "firing"]


def alert_key(a: dict) -> str:
    ident = a.get("fingerprint") or json.dumps(a.get("labels") or {}, sort_keys=True)
    return f"{ident}@{a.get('startsAt', '')}"


def alert_names(alerts: list[dict]) -> list[str]:
    return sorted({(a.get("labels") or {}).get("alertname", "?") for a in alerts})


def parse_ts(value: str | None) -> float | None:
    """Alertmanager / event times (2026-12-09T01:52:18.298Z) -> epoch seconds; None for empty or the zero time."""
    if not value or value.startswith("0001-"):
        return None
    try:
        return float(calendar.timegm(time.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")))
    except ValueError:
        return None


class Gate:
    """Decides which notifications start an investigation (rule 2 above). Thread-safe."""

    def __init__(self, quiet_s: float, daily_cap: int, clock: Callable[[], float] = time.time):
        self.quiet_s = quiet_s
        self.daily_cap = daily_cap
        self.clock = clock
        self.lock = threading.Lock()
        self.seen: dict[str, str] = {}      # alert key -> incident it belongs to
        self.incident: str | None = None    # the latest incident (open or closed, see _open)
        self.firing: set[str] = set()       # keys of the incident's alerts that are firing
        self.last_resolved: float | None = None
        self.running: str | None = None
        self.last_incident: str | None = None
        self.last_end: float | None = None
        self.day = ""
        self.today = 0

    def _count_day(self, now: float) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        if day != self.day:
            self.day, self.today = day, 0

    def _open(self, now: float) -> bool:
        if self.incident is None:
            return False
        if self.running or self.firing:
            return True
        return self.last_resolved is not None and now - self.last_resolved < self.quiet_s

    def _track(self, firing: list[dict], resolved: list[dict], now: float) -> None:
        """Which of the incident's alerts fire, from a notification that carries the group's whole state."""
        if self.incident is None:
            return
        now_firing = {alert_key(a) for a in firing if self.seen.get(alert_key(a)) == self.incident}
        gone = self.firing - now_firing
        if gone:
            ends = {alert_key(a): parse_ts(a.get("endsAt")) for a in resolved}
            # an alert missing from the notification without an end time has resolved by now at the latest
            times = [ends.get(k) or now for k in gone] + ([self.last_resolved] if self.last_resolved is not None else [])
            self.last_resolved = max(times)
        self.firing = now_firing

    def offer(self, alerts: list[dict], resolved: list[dict] | None = None) -> tuple[str, str, list[str]]:
        """alerts: the notification's firing Boutique alerts; resolved: its resolved ones.
        Returns ("start", incident id, keys) or ("skip", reason, new keys attached to the open incident)."""
        with self.lock:
            now = self.clock()
            self._count_day(now)
            was_open = self._open(now)
            new = [alert_key(a) for a in alerts if alert_key(a) not in self.seen]
            if new and not was_open:
                if self.today >= self.daily_cap:
                    return "skip", f"daily cap reached ({self.today} investigations today)", []
                incident = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now)) + "-" + "+".join(alert_names(alerts))
                self.seen.update({alert_key(a): incident for a in alerts if alert_key(a) not in self.seen})
                self.incident, self.firing, self.last_resolved = incident, set(), None
                self.running = incident
                self.today += 1
                self._track(alerts, resolved or [], now)
                return "start", incident, new
            if new:
                self.seen.update({k: self.incident for k in new})
            self._track(alerts, resolved or [], now)
            if not alerts:
                return "skip", "no firing Boutique alert", []
            if new:
                state = "investigation running" if self.running else "open"
                return "skip", f"attached to the open incident {self.incident} ({state})", new
            return "skip", f"already handled ({self.seen[alert_key(alerts[0])]})", []

    def finish(self, incident: str) -> None:
        with self.lock:
            if self.running == incident:
                self.running = None
            self.last_incident, self.last_end = incident, self.clock()

    def restore(self, events: list[dict]) -> None:
        """Rebuild the state from a previous run's events.jsonl. An investigation that was running when the receiver
        stopped counts as ended then (its alerts are not investigated again)."""
        with self.lock:
            for ev in events:
                kind, inc, t = ev.get("event"), ev.get("incident"), parse_ts(ev.get("time"))
                if kind in ("start", "skip"):
                    for k in ev.get("keys") or []:
                        self.seen[k] = inc or self.incident or "?"
                if kind == "start" and t is not None:
                    self._count_day(t)
                    self.today += 1
                    self.incident, self.last_resolved = inc, None
                    self.last_incident, self.last_end = inc, t
                if kind == "finish" and t is not None:
                    self.last_incident, self.last_end = inc, t
                if "firing" in ev and self.incident is not None:
                    before = self.firing
                    self.firing = {k for k in ev["firing"] if self.seen.get(k) == self.incident}
                    if before - self.firing:
                        ends = [parse_ts(e) for e in ev.get("ended") or []]
                        self.last_resolved = max([e for e in ends if e is not None] or [t or 0.0])

    def status(self) -> dict:
        with self.lock:
            now = self.clock()
            is_open = self._open(now)
            closes = (utc(self.last_resolved + self.quiet_s)
                      if is_open and not self.running and not self.firing and self.last_resolved else None)
            return {"running": self.running, "incident": self.incident if is_open else None,
                    "incident_firing": len(self.firing) if is_open else 0, "closes_at": closes,
                    "last_incident": self.last_incident, "last_end": utc(self.last_end) if self.last_end else None,
                    "today": self.today, "daily_cap": self.daily_cap, "quiet_s": self.quiet_s, "alerts_seen": len(self.seen)}


def describe_alerts(alerts: list[dict]) -> str:
    lines = []
    for a in sorted(alerts, key=lambda x: x.get("startsAt", "")):
        labels, ann = a.get("labels") or {}, a.get("annotations") or {}
        start = (a.get("startsAt") or "")[:19].replace("T", " ")
        summary = ann.get("summary", "").rstrip("。")
        lines.append(f"- {labels.get('alertname', '?')}（{start} UTC 开始）：{summary}。{ann.get('description', '')}".rstrip())
    return "\n".join(lines)


def build_prompt(alerts: list[dict], obs: dict, ns: str = NS) -> str:
    """The fourth bank's prompt (scripts/holmes_pilot.py build_prompt, version v4), with the alerts in place of the
    user's complaint."""
    from holmes_pilot import CHECK_STEPS, FORMAT_V4, PROD_FRAME_V3

    return (PROD_FRAME_V3 + f"命名空间 {ns} 里出了问题。告警系统报告：\n{describe_alerts(alerts)}\n"
            f"监控看到的用户侧情况：{remediate.describe(obs, checkout=True)}\n\n"
            f"请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n{CHECK_STEPS}\n\n{FORMAT_V4}")


def parse_answer(text: str) -> dict | None:
    """The last ```json block of the agent's answer."""
    for block in reversed(re.findall(r"```json\s*(\{.*?\})\s*```", text or "", flags=re.S)):
        try:
            return json.loads(block)
        except json.JSONDecodeError:
            continue
    return None


def usage(resp: dict) -> dict:
    meta = resp.get("metadata") or {}
    costs = meta.get("costs") or {}
    out = {k: costs.get(k) for k in ("prompt_tokens", "completion_tokens", "cached_tokens", "total_tokens", "total_cost")
           if costs.get(k) is not None}
    if out.get("total_tokens"):
        out["cny_estimate"] = round(out["total_tokens"] / 1e6 * CNY_PER_M_TOKENS, 3)
    return out


def render_report(rec: dict) -> str:
    lines = [f"# 告警排障 {rec['incident']}", "",
             f"- 集群：{rec['cluster']}，命名空间 {rec['namespace']}",
             "- 告警：", *("  " + line for line in describe_alerts(rec["alerts"]).splitlines())]
    if rec.get("observed"):
        lines.append(f"- 排查前 {OBSERVE_SECONDS} 秒的用户侧情况：{remediate.describe(rec['observed'], checkout=True)}")
    u = rec.get("usage") or {}
    spent = (f"，token {u['total_tokens']:,}（约 {u['cny_estimate']} 元）" if u.get("total_tokens") else "")
    if rec.get("record_only"):
        lines.append(f"- 只记录模式：{rec.get('started_at')} 本该开始排查，没有调用 Agent（下面没有结论）")
    else:
        lines.append(f"- 排查：{rec.get('started_at')} 开始，用时 {rec.get('seconds', '?')} 秒，"
                     f"工具调用 {len(rec.get('tool_calls') or [])} 次{spent}")
    if rec.get("error"):
        lines += ["", "## 出错", "", f"```\n{rec['error']}\n```"]
    ans = rec.get("answer")
    if ans:
        lines += ["", "## 结论", "", "| 角色 | 对象 | 机制 | 原因 | 把握 |", "| --- | --- | --- | --- | --- |"]
        for rc in ans.get("root_causes") or []:
            cells = [rc.get("role", ""), rc.get("object", ""), rc.get("mechanism", ""), rc.get("cause", ""), rc.get("confidence", "")]
            lines.append("| " + " | ".join(str(c).replace("|", "/").replace("\n", " ") for c in cells) + " |")
        if ans.get("unexplained"):
            lines += ["", "未解释的症状：", *(f"- {x}" for x in ans["unexplained"])]
        if ans.get("explanation"):
            lines += ["", f"一句话：{ans['explanation']}"]
    elif rec.get("analysis"):
        lines += ["", "回答里没有能解析的 JSON 结论，见下面的完整回答。"]
    if rec.get("analysis"):
        lines += ["", "## Agent 的完整回答", "", rec["analysis"]]
    return "\n".join(lines) + "\n"


class Receiver:
    """chat=None: record-only mode (no agent is called)."""

    def __init__(self, cluster: str, out: Path, gate: Gate, observe: Callable[[str], dict],
                 chat: Callable[[str, str], dict] | None, system_prompt: str, clock: Callable[[], float] = time.time):
        self.cluster, self.out, self.gate = cluster, out, gate
        self.observe, self.chat, self.system_prompt, self.clock = observe, chat, system_prompt, clock
        self.out.mkdir(parents=True, exist_ok=True)
        self.events = self.out / "events.jsonl"
        self.write_lock = threading.Lock()
        if self.events.exists():
            past = [json.loads(x) for x in self.events.read_text(encoding="utf-8").splitlines() if x.strip()]
            self.gate.restore(past)

    def events_since(self, since: str = "") -> list[dict]:
        if not self.events.exists():
            return []
        with self.write_lock:
            lines = self.events.read_text(encoding="utf-8").splitlines()
        return [e for e in (json.loads(x) for x in lines if x.strip()) if e.get("time", "") >= since]

    def log(self, event: str, **fields) -> None:
        rec = {"time": utc(self.clock()), "event": event, **fields}
        with self.write_lock, self.events.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        print(json.dumps(rec, ensure_ascii=False), flush=True)

    def handle(self, payload: dict, inline: bool = False) -> tuple[str, str]:
        resolved = [a for a in boutique_alerts(payload) if a.get("status") == "resolved"]
        alerts = firing_boutique_alerts(payload)
        decision, info, keys = self.gate.offer(alerts, resolved)
        firing = sorted(self.gate.firing)
        if resolved:
            self.log("resolved", alerts=alert_names(resolved), keys=[alert_key(a) for a in resolved],
                     ended=[a.get("endsAt") for a in resolved], firing=firing)
        if decision == "start":
            self.log("start", incident=info, alerts=alert_names(alerts), keys=keys, firing=firing)
            if inline:
                self.investigate(info, alerts)
            else:
                threading.Thread(target=self.investigate, args=(info, alerts), daemon=True, name=info).start()
        elif alerts:
            self.log("skip", reason=info, alerts=alert_names(alerts), keys=keys,
                     incident=self.gate.seen.get(alert_key(alerts[0])), firing=firing)
        return decision, info

    def investigate(self, incident: str, alerts: list[dict]) -> dict:
        rec: dict = {"incident": incident, "cluster": self.cluster, "namespace": NS,
                     "alerts": [{k: a.get(k) for k in ("labels", "annotations", "startsAt", "fingerprint")} for a in alerts]}
        started = self.clock()
        try:
            rec["observed"] = self.observe(utc(started - OBSERVE_SECONDS))
            rec["prompt"] = build_prompt(alerts, rec["observed"])
            rec["started_at"] = utc(self.clock())
            if self.chat is None:
                rec["record_only"] = True
                return rec
            t0 = self.clock()
            resp = self.chat(rec["prompt"], self.system_prompt)
            rec["seconds"] = round(self.clock() - t0)
            rec["analysis"] = resp.get("analysis", "")
            rec["answer"] = parse_answer(rec["analysis"])
            rec["usage"] = usage(resp)
            rec["tool_calls"] = resp.get("tool_calls") or []
            rec["metadata"] = resp.get("metadata")
            rec["conversation_history"] = resp.get("conversation_history")
        except Exception as exc:   # record and go on: the next incident must still be handled
            rec["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            rec["finished_at"] = utc(self.clock())
            folder = self.out / incident
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "incident.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
            (folder / "report.md").write_text(render_report(rec), encoding="utf-8")
            self.gate.finish(incident)
            causes = [f"{c.get('object')}:{c.get('mechanism')}" for c in (rec.get("answer") or {}).get("root_causes") or []]
            self.log("finish", incident=incident, keys=[], seconds=rec.get("seconds"), error=rec.get("error"),
                     root_causes=causes, usage=rec.get("usage"), record_only=bool(rec.get("record_only")))
        return rec


def kubectl_observe(kubeconfig: str) -> Callable[[str], dict]:
    """triage.remediate.observe over the read-only account: it only reads the frontend's logs."""

    class _Logs:
        k = KubectlRunner(kubeconfig=kubeconfig)

        def _run(self, args, timeout):
            return self.k.run(args, timeout=timeout)

    return lambda since: remediate.observe(_Logs(), since, min_seconds=15, max_seconds=90, span_from_since=True)


def holmes_chat(url: str, timeout: float) -> Callable[[str, str], dict]:
    def chat(prompt: str, system_prompt: str) -> dict:
        body = json.dumps({"ask": prompt, "additional_system_prompt": system_prompt, "stream": False}).encode("utf-8")
        req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"HolmesGPT answered HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:500]}") from None
    return chat


def make_handler(receiver: Receiver):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            url = urlparse(self.path)
            if url.path == "/healthz":
                self._send(200, "ok")
            elif url.path == "/status":
                self._send(200, {"cluster": receiver.cluster, "record_only": receiver.chat is None, **receiver.gate.status()})
            elif url.path == "/events":
                self._send(200, receiver.events_since((parse_qs(url.query).get("since") or [""])[0]))
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):  # noqa: N802
            if self.path != "/alertmanager":
                self._send(404, {"error": "not found"})
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except json.JSONDecodeError:
                self._send(400, {"error": "body is not JSON"})
                return
            decision, info = receiver.handle(payload)
            self._send(200, {"decision": decision, "info": info})

        def log_message(self, fmt, *args):  # the events log is enough
            pass

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cluster", required=True)
    ap.add_argument("--holmes-url", help="HolmesGPT's HTTP server (not with --record-only)")
    ap.add_argument("--record-only", action="store_true", help="do everything except calling the agent (alert coverage)")
    ap.add_argument("--out", default="/out")
    ap.add_argument("--kubeconfig", default="/creds/diag.kubeconfig", help="the read-only account, for the frontend's logs")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--quiet", type=float, default=900,
                    help="an incident closes this many seconds after its last alert resolved; until then new alerts join it")
    ap.add_argument("--daily-cap", type=int, default=30, help="most investigations per UTC day (guards against a flapping alert)")
    ap.add_argument("--timeout", type=float, default=1800, help="seconds to wait for HolmesGPT's answer")
    args = ap.parse_args()
    if bool(args.holmes_url) == args.record_only:
        sys.exit("give exactly one of --holmes-url and --record-only")
    if not Path(args.kubeconfig).is_file():
        sys.exit(f"missing {args.kubeconfig} (scripts/Start-AlertTriage.ps1 mints it)")
    system_prompt = (REPO / "holmes" / "prompts" / "system-v3.md").read_text(encoding="utf-8")
    chat = None if args.record_only else holmes_chat(args.holmes_url, args.timeout)
    receiver = Receiver(args.cluster, Path(args.out), Gate(args.quiet, args.daily_cap),
                        kubectl_observe(args.kubeconfig), chat, system_prompt)
    receiver.log("receiver_start", keys=[], holmes=args.holmes_url, record_only=args.record_only,
                 quiet_s=args.quiet, daily_cap=args.daily_cap)
    ThreadingHTTPServer(("0.0.0.0", args.port), make_handler(receiver)).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
