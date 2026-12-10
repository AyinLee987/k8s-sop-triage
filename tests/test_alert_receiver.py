"""Offline tests for the alert receiver (scripts/alert_receiver.py): no cluster, no model."""
import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import alert_receiver as ar  # noqa: E402
import holmes_pilot  # noqa: E402

OBS = {"since": "2026-12-09T03:00:00Z", "seconds": 150, "requests": 120, "slow_180ms": 60, "share_slow": 0.5,
       "p50_ms": 190, "p90_ms": 420, "p99_ms": 600, "http_500": 0, "checkout_attempts": 2, "checkout_failed": 0,
       "checkout_p50_ms": 650, "card_rejected": 0, "resolved": False}
ANSWER = """查到了。
```json
{"root_causes": [{"object": "boutique/Pod/productcatalogservice", "role": "primary", "mechanism": "network", "cause": "约 200ms 网络延迟", "confidence": "high"}],
 "not_causes": [], "unexplained": [], "explanation": "productcatalogservice 的网络慢。"}
```"""


def alert(name="BoutiqueSlowRequests", fp="fp1", start="2026-12-09T03:01:00Z", status="firing", ns="boutique"):
    return {"status": status, "labels": {"alertname": name, "namespace": ns, "severity": "warning"},
            "annotations": {"summary": "Online Boutique 的页面变慢了", "description": "最近 2 分钟 50% 超过 180 毫秒。"},
            "startsAt": start, "endsAt": "0001-01-01T00:00:00Z", "fingerprint": fp}


class Clock:
    def __init__(self, t=1_765_249_200.0):   # 2025-12-09T03:00:00Z
        self.t = t

    def __call__(self):
        return self.t


def test_only_firing_boutique_alerts_count():
    payload = {"alerts": [alert(), alert("CPUThrottlingHigh", "fp2"), alert(fp="fp3", status="resolved"),
                          alert(fp="fp4", ns="monitoring")]}
    assert [a["fingerprint"] for a in ar.firing_boutique_alerts(payload)] == ["fp1"]


def resolved(a, ends):
    return {**a, "status": "resolved", "endsAt": ends}


def test_gate_one_incident_one_investigation():
    clock = Clock()
    gate = ar.Gate(quiet_s=900, daily_cap=30, clock=clock)
    a1 = alert()
    d, inc, keys = gate.offer([a1])
    assert d == "start" and inc.endswith("-BoutiqueSlowRequests") and keys == ["fp1@2026-12-09T03:01:00Z"]
    assert gate.offer([a1])[0] == "skip"                                       # Alertmanager repeats the same alert
    a2 = alert("BoutiqueCheckoutSlow", "fp2")
    d, why, _ = gate.offer([a1, a2])                                          # a second alert while it runs
    assert d == "skip" and "attached" in why and gate.seen["fp2@2026-12-09T03:01:00Z"] == inc
    gate.finish(inc)
    clock.t += 3600                                                           # still firing an hour later: still open
    d, why, _ = gate.offer([a1, a2, alert("BoutiqueServerErrors", "fp3")])
    assert d == "skip" and "attached" in why and gate.status()["incident"] == inc
    # all resolve (a notification carries the group's state: fp3 is gone without a resolved entry)
    gate.offer([], [resolved(a1, ar.utc(clock.t)), resolved(a2, ar.utc(clock.t))])
    st = gate.status()
    assert st["incident"] == inc and st["incident_firing"] == 0 and st["closes_at"] == ar.utc(clock.t + 900)
    clock.t += 600                                                            # within the quiet time: same incident
    d, why, _ = gate.offer([alert(start="2026-12-09T04:20:00Z")])
    assert d == "skip" and "attached" in why
    gate.offer([], [resolved(alert(start="2026-12-09T04:20:00Z"), ar.utc(clock.t))])
    clock.t += 901                                                            # closed: a new alert is a new incident
    assert gate.status()["incident"] is None
    d, inc2, _ = gate.offer([alert(start="2026-12-09T04:40:00Z")])
    assert d == "start" and inc2 != inc


def test_fl01_flapping_alert_stays_one_incident():
    """cov1 FL01: fired 12:09:48, investigation 12:10:42-12:10:56, resolved 12:18:48, fired again 12:23:18."""
    clock = Clock(ar.parse_ts("2026-12-09T12:10:42Z"))
    gate = ar.Gate(quiet_s=900, daily_cap=30, clock=clock)
    first = alert(start="2026-12-09T12:09:48Z")
    d, inc, _ = gate.offer([first])
    clock.t += 14
    gate.finish(inc)
    clock.t = ar.parse_ts("2026-12-09T12:20:11Z")
    gate.offer([], [resolved(first, "2026-12-09T12:18:48Z")])
    clock.t = ar.parse_ts("2026-12-09T12:23:59Z")
    d, why, _ = gate.offer([alert(start="2026-12-09T12:23:18Z")])
    assert d == "skip" and inc in why                                         # the old cooldown rule started a second one


def test_gate_daily_cap():
    clock = Clock()
    gate = ar.Gate(quiet_s=0, daily_cap=2, clock=clock)
    for i in range(2):
        a = alert(fp=f"a{i}")
        d, inc, _ = gate.offer([a])
        assert d == "start"
        gate.finish(inc)
        gate.offer([], [resolved(a, ar.utc(clock.t))])
        clock.t += 1
    d, why, keys = gate.offer([alert(fp="a9")])
    assert d == "skip" and "daily cap" in why and keys == []


def test_prompt_is_the_fourth_bank_prompt_with_the_alerts():
    p = ar.build_prompt([alert()], OBS)
    assert p.startswith(holmes_pilot.PROD_FRAME_V3)
    assert holmes_pilot.CHECK_STEPS in p and p.endswith(holmes_pilot.FORMAT_V4)
    assert "告警系统报告：\n- BoutiqueSlowRequests（2026-12-09 03:01:00 UTC 开始）：Online Boutique 的页面变慢了。最近 2 分钟" in p
    assert "下单请求耗时中位数 650 毫秒" in p and "用户反馈" not in p


def test_parse_answer_takes_the_last_json_block():
    assert ar.parse_answer(ANSWER)["root_causes"][0]["mechanism"] == "network"
    assert ar.parse_answer("no json here") is None
    assert ar.parse_answer('```json\n{"a": 1}\n```\n```json\n{broken\n```') == {"a": 1}


def test_receiver_records_an_investigation(tmp_path):
    clock = Clock()
    calls = []

    def chat(prompt, system):
        calls.append((prompt, system))
        return {"analysis": ANSWER, "tool_calls": [{"tool_name": "kubectl_describe"}], "conversation_history": [],
                "metadata": {"costs": {"prompt_tokens": 90000, "completion_tokens": 10000, "total_tokens": 100000}}}

    rec = ar.Receiver("sop-lab-3", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, chat, "SYSTEM-V3", clock)
    decision, inc = rec.handle({"alerts": [alert(), alert("CPUThrottlingHigh", "x")]}, inline=True)
    assert decision == "start" and calls and calls[0][1] == "SYSTEM-V3"
    data = json.loads((tmp_path / inc / "incident.json").read_text(encoding="utf-8"))
    assert data["answer"]["root_causes"][0]["object"] == "boutique/Pod/productcatalogservice"
    assert data["usage"]["cny_estimate"] == 0.021 and "error" not in data
    report = (tmp_path / inc / "report.md").read_text(encoding="utf-8")
    assert "| primary | boutique/Pod/productcatalogservice | network |" in report and "约 0.021 元" in report
    events = [json.loads(x) for x in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["event"] for e in events] == ["start", "finish"]
    assert events[1]["root_causes"] == ["boutique/Pod/productcatalogservice:network"]


def test_a_failed_investigation_is_recorded_and_frees_the_gate(tmp_path):
    clock = Clock()

    def chat(prompt, system):
        raise RuntimeError("HolmesGPT answered HTTP 500: boom")

    rec = ar.Receiver("sop-lab-3", tmp_path, ar.Gate(0, 30, clock), lambda since: OBS, chat, "S", clock)
    _, inc = rec.handle({"alerts": [alert()]}, inline=True)
    data = json.loads((tmp_path / inc / "incident.json").read_text(encoding="utf-8"))
    assert "HTTP 500" in data["error"] and rec.gate.running is None
    assert "## 出错" in (tmp_path / inc / "report.md").read_text(encoding="utf-8")


def test_restart_does_not_investigate_the_same_alert_again(tmp_path):
    clock = Clock()
    chat = lambda p, s: {"analysis": ANSWER}  # noqa: E731
    first = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, chat, "S", clock)
    first.handle({"alerts": [alert()]}, inline=True)
    clock.t += 3600
    second = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, chat, "S", clock)
    assert second.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert second.gate.today == 1 and second.gate.status()["incident"]      # restored as open: its alert still fires
    second.handle({"alerts": [resolved(alert(), ar.utc(clock.t))]}, inline=True)
    third = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, chat, "S", clock)
    assert third.gate.status()["closes_at"] == ar.utc(clock.t + 900)          # the resolution survives a restart too
    clock.t += 901
    assert third.handle({"alerts": [alert(start="2026-12-09T05:00:00Z")]}, inline=True)[0] == "start"


def test_http_endpoints(tmp_path):
    clock = Clock()
    done = threading.Event()

    def chat(p, s):
        done.set()
        return {"analysis": ANSWER}

    rec = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, chat, "S", clock)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ar.make_handler(rec))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert json.loads(urllib.request.urlopen(base + "/healthz").read()) == "ok"
        req = urllib.request.Request(base + "/alertmanager", data=json.dumps({"alerts": [alert()]}).encode(),
                                     headers={"Content-Type": "application/json"})
        assert json.loads(urllib.request.urlopen(req).read())["decision"] == "start"
        assert done.wait(5)
        status = json.loads(urllib.request.urlopen(base + "/status").read())
        assert status["cluster"] == "c" and status["today"] == 1
    finally:
        srv.shutdown()


def test_record_only_calls_no_agent_and_keeps_the_prompt(tmp_path):
    clock = Clock()
    rec = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, None, "S", clock)
    decision, inc = rec.handle({"alerts": [alert()]}, inline=True)
    assert decision == "start"
    data = json.loads((tmp_path / inc / "incident.json").read_text(encoding="utf-8"))
    assert data["record_only"] is True and data["prompt"].startswith(holmes_pilot.PROD_FRAME_V3)
    assert "analysis" not in data and "error" not in data and rec.gate.running is None
    assert "只记录模式" in (tmp_path / inc / "report.md").read_text(encoding="utf-8")
    events = [json.loads(x) for x in (tmp_path / "events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert events[-1]["event"] == "finish" and events[-1]["record_only"] is True
    clock.t += 60   # the gate works as in a real run: a new alert while the incident is open joins it
    assert "attached" in rec.handle({"alerts": [alert("BoutiqueCheckoutSlow", "fp2")]}, inline=True)[1]


def test_events_endpoint_and_record_only_status(tmp_path):
    clock = Clock()
    rec = ar.Receiver("c", tmp_path, ar.Gate(900, 30, clock), lambda since: OBS, None, "S", clock)
    rec.handle({"alerts": [alert()]}, inline=True)
    rec.handle({"alerts": [resolved(alert(), ar.utc(clock.t))]}, inline=True)
    clock.t += 3600
    rec.handle({"alerts": [alert(fp="later", start="2026-12-09T04:00:00Z")]}, inline=True)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ar.make_handler(rec))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert json.loads(urllib.request.urlopen(base + "/status").read())["record_only"] is True
        everything = json.loads(urllib.request.urlopen(base + "/events").read())
        later = json.loads(urllib.request.urlopen(base + "/events?since=" + ar.utc(clock.t)).read())
        assert len(everything) == 5 and [e["event"] for e in later] == ["start", "finish"]
    finally:
        srv.shutdown()
