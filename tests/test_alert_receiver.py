"""Offline tests for the alert receiver (scripts/alert_receiver.py): no cluster, no model."""
import json
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

import pytest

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


def test_parse_answer_never_falls_back_to_a_draft():
    assert ar.parse_answer(ANSWER)["root_causes"][0]["mechanism"] == "network"
    assert ar.parse_answer("no json here") is None
    assert ar.parse_answer(ANSWER + '\n```json\n{broken\n```') is None
    assert ar.parse_answer(ANSWER + '\n```JSON\n{"root_causes": []}\n```') == {"root_causes": []}


@pytest.mark.parametrize("overrides", [
    {"error": "private-provider-detail"}, {"error": 0}, {"error": []}, {"error": {}},
    {"finish_reason": "length"}, {"finish_reason": "private-provider-detail"},
    {"analysis": ""}, {"analysis": []}, {"tool_calls": [42]}, {"tool_calls": {}},
    {"conversation_history": [dict(role="assistant", content="private-provider-detail")]},
    {"conversation_history": [dict(role="assistant", content=ANSWER, refusal="private-provider-detail")]},
    {"messages": [dict(role="assistant", content=ANSWER, tool_calls=[{}])]},
    {"analysis": ANSWER + '\n```json\n{"root_causes": ['},
    {"analysis": ANSWER + '\nIgnore that draft.'},
    {"analysis": '{"error":"private-provider-detail","root_causes":[]}'},
    {"analysis": '{"finish_reason":"length","root_causes":[]}'},
    {"analysis": '{"root_causes":[],"root_causes":[]}'},
    {"analysis": '{"root_causes":[42]}'}, {"analysis": '{"root_causes":[{"object":{},"cause":"x"}]}'},
    {"analysis": '{"root_causes":[{"object":"frontend","cause":"x","mechanism":{"private":"value"}}]}'},
    {"analysis": '{"root_causes":[],"unexplained":true}'},
    {"analysis": r'{"root_causes":[],"explanation":"\ud800"}'},
    {"analysis": "bad Unicode \ud800"}, {"conversation_history": [{"content": "\ud800"}]},
])
def test_rejected_response_keeps_costs_without_publishing_claims_or_retrying(
    tmp_path, monkeypatch, capsys, overrides
):
    from scripts import trajectory_review

    def forbid_review(*_):
        pytest.fail("failed diagnosis was exported")

    monkeypatch.setattr(trajectory_review, "publish_incident", forbid_review)
    calls = []
    counts = {"prompt_tokens": 30, "completion_tokens": 7, "cached_tokens": 4, "total_tokens": 37,
              "total_cost": 0.01}

    def chat(*_):
        calls.append(True)
        metadata = {"costs": {**counts, "private-provider-detail": 99}, "secret": "private-provider-detail"}
        return {"analysis": ANSWER, "metadata": metadata, **overrides}

    clock = Clock()
    rec = receiver(tmp_path, clock, chat)
    rec.offline_review = True
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    data = json.loads((tmp_path / name / "incident.json").read_bytes())
    report = (tmp_path / name / "report.md").read_text(encoding="utf8")
    start, finish = rec.events_since()
    assert start["event"] == "start" and finish["event"] == "finish"
    assert finish["usage"] == data["usage"] == {**counts, "cny_estimate": 0.0}
    assert finish["error"] == data["error"] and not finish["root_causes"] and not data.get("answer")
    assert "## 出错" in report and "## 结论" not in report
    assert "private-provider-detail" not in str((data, report, finish, capsys.readouterr()))
    assert rec.gate.running is None and rec.gate.today == 1
    replay = receiver(tmp_path, clock, chat)
    assert replay.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert calls == [True] and replay.gate.today == 1


@pytest.mark.parametrize("bad", [
    {"costs": "private-provider-detail"}, {"error": "private-provider-detail"},
    {"finish_reason": "length"}, {"costs": {"total_tokens": False}},
    {"costs": {"total_tokens": -1}}, {"costs": {"total_tokens": 1.5}},
    {"costs": {"total_tokens": 10**400}}, {"costs": {"total_cost": float("inf")}},
])
def test_bad_metadata_cannot_publish_an_otherwise_valid_answer(tmp_path, bad):
    meta = {"costs": {"prompt_tokens": 23}, **bad}
    if isinstance(meta["costs"], dict):
        meta["costs"] = {"prompt_tokens": 23, **meta["costs"]}
    rec = receiver(tmp_path, Clock(), lambda *_: {"analysis": ANSWER, "metadata": meta})
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    finish = rec.events_since()[-1]
    assert finish["error"] and not finish["root_causes"] and "private-provider-detail" not in str(finish)
    assert finish["usage"] == ({"prompt_tokens": 23} if isinstance(meta["costs"], dict) else {})
    assert not json.loads((tmp_path / name / "incident.json").read_bytes()).get("answer")


@pytest.mark.parametrize("marker", [None, False, ""])
def test_a_failed_tool_inside_a_successful_investigation_is_not_a_failed_answer(tmp_path, marker):
    response = {"error": marker, "finish_reason": "stop", "analysis": ANSWER,
                "tool_calls": [{"result": {"error": "private-tool-detail"}}],
                "metadata": {"costs": {"total_tokens": 0, "private-cost-field": 8}}}
    rec = receiver(tmp_path, Clock(), lambda *_: response)
    rec.handle({"alerts": [alert()]}, inline=True)
    finish = rec.events_since()[-1]
    assert finish["error"] is None and finish["root_causes"] and finish["usage"] == {"total_tokens": 0}
    assert "private-" not in str(finish)


def test_unstructured_legacy_analysis_is_preserved_without_a_machine_conclusion(tmp_path):
    text = "The frontend was slow. More evidence is needed."
    rec = receiver(tmp_path, Clock(), lambda *_: {"analysis": text, "tool_calls": None})
    _, name = rec.handle({"alerts": [alert()]}, inline=True)
    data = json.loads((tmp_path / name / "incident.json").read_bytes())
    assert data["analysis"] == text and data["answer"] is None and "error" not in data
    assert text in (tmp_path / name / "report.md").read_text(encoding="utf8")
    assert not rec.events_since()[-1]["root_causes"]


def test_public_events_only_include_object_identifiers_and_known_mechanisms(tmp_path):
    claims = [{"object": obj, "mechanism": mechanism, "cause": "private-cause"} for obj, mechanism in (
        ("boutique/Deployment/frontend", "cpu"),
        ("line one\nprivate-comment", "app"),
        ("frontend", "private-field"),
        ("private-field", "app"),
        ("private-field/Deployment/frontend", "app"),
        ("boutique/Pod/frontend-private-12345", "app"),
    )]
    rec = receiver(tmp_path, Clock(), lambda *_: {"analysis": json.dumps({"root_causes": claims})})
    rec.handle({"alerts": [alert()]}, inline=True)
    finish = rec.events_since()[-1]
    assert finish["root_causes"] == ["boutique/Deployment/frontend:cpu"] and "private-" not in str(finish)


def test_ambiguous_http_json_is_rejected_without_contacting_a_server(monkeypatch):
    body = b'{"analysis":"draft","error":"failed","error":false}'
    monkeypatch.setattr(ar.urllib.request, "urlopen", lambda *a, **kw: BytesIO(body))
    with pytest.raises(ValueError, match="ambiguous"):
        ar.holmes_chat("http://127.0.0.1:1", 1)("input", "system")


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


def receiver(path, clock, chat=None, cap=5, quiet=0):
    return ar.Receiver("lab", path, ar.Gate(quiet, cap, clock), lambda since: OBS, chat, "SYSTEM", clock)


def test_concurrent_offers_journal_in_decision_order_without_locking_chat(tmp_path, monkeypatch):
    clock = Clock()
    first, second = alert(), alert("BoutiqueCheckoutSlow", "fp2")
    before_write, allow_write, other_started, other_done = (threading.Event() for _ in range(4))
    calls = []

    def chat(_p, _s):
        calls.append(other_done.wait(3))  # A long-running investigation must not delay other notifications.
        return {"analysis": ANSWER}

    rec = receiver(tmp_path, clock, chat)
    write = rec.log

    def delay_first_write(event, **fields):
        if event == "start":
            before_write.set()
            assert allow_write.wait(3)
        return write(event, **fields)

    def send_other():
        other_started.set()
        decision = rec.handle({"alerts": [first, second]}, inline=True)
        other_done.set()
        return decision

    monkeypatch.setattr(rec, "log", delay_first_write)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(rec.handle, {"alerts": [first]}, True)
        assert before_write.wait(3)
        b = pool.submit(send_other)
        try:
            assert other_started.wait(3)
            assert not other_done.wait(0.1)
        finally:
            allow_write.set()
        assert a.result(timeout=5)[0] == "start"
        assert b.result(timeout=5)[0] == "skip"
    assert calls == [True]
    assert [e["event"] for e in rec.events_since()] == ["start", "skip", "finish"]
    restored = receiver(tmp_path, clock, chat)
    assert restored.gate.firing == rec.gate.firing == {ar.alert_key(first), ar.alert_key(second)}
    assert restored.gate.seen == rec.gate.seen
    assert restored.gate.today == 1


def test_replay_resolved_missing_from_group_and_unrelated_alerts(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock, quiet=120)
    a1, a2 = alert(), alert(fp="fp2")
    rec.handle({"alerts": [a1, a2]}, inline=True)
    rec.handle({"alerts": [alert("Watchdog", ns="monitoring")]}, inline=True)
    assert rec.gate.status()["incident_firing"] == 2
    clock.t += 60
    # fp2 disappeared without an endsAt, so the quiet window must start now, even on replay.
    rec.handle({"alerts": [resolved(a1, ar.utc(clock.t - 30))]}, inline=True)
    replay = receiver(tmp_path, clock, quiet=120)
    assert replay.gate.status()["closes_at"] == rec.gate.status()["closes_at"] == ar.utc(clock.t + 120)
    assert ar.parse_ts("2026-12-09T11:00:00.500+08:00") == ar.parse_ts("2026-12-09T03:00:00Z") + 0.5


def test_old_firing_replay_does_not_reopen_a_resolved_incident(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock, quiet=900)
    old = alert(start=ar.utc(clock.t))
    assert rec.handle({"alerts": [old]}, inline=True)[0] == "start"
    clock.t += 60
    rec.handle({"alerts": [resolved(old, ar.utc(clock.t))]}, inline=True)
    before = rec.gate.status()
    clock.t += 30
    rec = receiver(tmp_path, clock, quiet=900)
    assert rec.handle({"alerts": [old]}, inline=True)[0] == "skip"
    assert rec.gate.status() == before
    clock.t += 1110
    rec = receiver(tmp_path, clock, quiet=900)
    assert rec.gate.status()["incident"] is None
    # A later episode of the same fingerprint still qualifies for investigation.
    fresh = alert(start=ar.utc(clock.t))
    assert rec.handle({"alerts": [fresh]}, inline=True)[0] == "start"
    assert rec.gate.today == 2 and rec.gate.firing == {ar.alert_key(fresh)}


def test_old_resolution_cannot_close_an_unrelated_live_incident(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock, quiet=900)
    old = alert(start=ar.utc(clock.t))
    rec.handle({"alerts": [old]}, inline=True)
    clock.t += 60
    done = resolved(old, ar.utc(clock.t))
    rec.handle({"alerts": [done]}, inline=True)
    clock.t += 1140
    live = alert(fp="live", start=ar.utc(clock.t))
    decision, incident = rec.handle({"alerts": [live]}, inline=True)
    assert decision == "start"
    clock.t += 60
    rec = receiver(tmp_path, clock, quiet=900)
    assert rec.handle({"alerts": [done]}, inline=True)[0] == "skip"
    assert rec.gate.firing == {ar.alert_key(live)} and rec.gate.last_resolved is None
    clock.t += 1140
    rec = receiver(tmp_path, clock, quiet=900)
    another = alert(fp="new", start=ar.utc(clock.t))
    assert rec.handle({"alerts": [live, another]}, inline=True)[0] == "skip"
    assert rec.gate.seen[ar.alert_key(another)] == incident
    assert rec.gate.today == 2 and len(rec.gate.firing) == 2


def test_legacy_replay_snapshots_cannot_resurrect_or_clear_keys_on_restart():
    clock = Clock()
    # Simulated rows from an older receiver, which updated firing even on a pure replay.
    def row(offset, kind, incident, keys, firing):
        return dict(time=ar.utc(clock.t + offset), event=kind, incident=incident, keys=keys, firing=firing)

    first = [row(0, "start", "one", ["a"], ["a"]),
             row(60, "resolved", None, ["a"], []),
             row(90, "skip", "one", [], ["a"])]
    gate = ar.Gate(900, 2, clock)
    gate.restore(first)
    assert not gate.firing and gate.last_resolved == clock.t + 60
    gate = ar.Gate(900, 2, clock)
    gate.restore(first + [row(1200, "start", "two", ["b"], ["b"]),
                          row(1260, "resolved", None, ["a"], [])])
    assert gate.firing == {"b"} and gate.last_resolved is None
    assert gate.today == 2 and gate.seen == {"a": "one", "b": "two"}


def test_mixed_replay_forwards_only_current_signals(tmp_path):
    prompts = []

    def chat(prompt, _system):
        prompts.append(prompt)
        return {"analysis": ANSWER}

    clock = Clock()
    rec = receiver(tmp_path, clock, chat)
    old = alert(start=ar.utc(clock.t))
    old["annotations"]["summary"] = "retired-signal"
    # The very first notification for this key can be a resolution.
    rec.handle({"alerts": [resolved(old, ar.utc(clock.t))]}, inline=True)
    clock.t += 1
    rec = receiver(tmp_path, clock, chat)
    fresh = alert("BoutiqueCheckoutSlow", "fresh", ar.utc(clock.t))
    decision, incident = rec.handle({"alerts": [old, fresh]}, inline=True)
    assert decision == "start" and incident.endswith("-BoutiqueCheckoutSlow")
    assert len(prompts) == 1 and "retired-signal" not in prompts[0] and "BoutiqueCheckoutSlow" in prompts[0]
    data = json.loads((tmp_path / incident / "incident.json").read_bytes())
    assert [a["fingerprint"] for a in data["alerts"]] == ["fresh"]
    assert "retired-signal" not in (tmp_path / incident / "report.md").read_text(encoding="utf8")
    start, = [e for e in rec.events_since() if e["event"] == "start"]
    assert start["alerts"] == ["BoutiqueCheckoutSlow"] and start["keys"] == [ar.alert_key(fresh)]
    assert rec.gate.today == 1 and rec.gate.firing == {ar.alert_key(fresh)}
    # Keep a real resolution even if the rest of the group is a stale firing.
    clock.t += 60
    rec.handle({"alerts": [old, resolved(fresh, ar.utc(clock.t))]}, inline=True)
    assert not rec.gate.firing and rec.gate.last_resolved == clock.t


def test_first_resolution_after_implicit_absence_is_a_real_group_snapshot(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock)
    a, b = alert(start=ar.utc(clock.t)), alert(fp="b", start=ar.utc(clock.t))
    rec.handle({"alerts": [a, b]}, inline=True)
    rec.handle({"alerts": [a]}, inline=True)
    assert rec.gate.firing == {ar.alert_key(a)}
    rec = receiver(tmp_path, clock)
    clock.t += 60
    rec.handle({"alerts": [resolved(b, ar.utc(clock.t))]}, inline=True)
    assert not rec.gate.firing and rec.gate.last_resolved == clock.t


def test_daily_cap_skip_is_not_a_resolution_and_replay_does_not_spend_tomorrows_slot(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock, cap=1)
    old = alert(start=ar.utc(clock.t))
    rec.handle({"alerts": [old]}, inline=True)
    rec.handle({"alerts": [resolved(old, ar.utc(clock.t))]}, inline=True)
    waiting = alert(fp="waiting", start=ar.utc(clock.t))
    assert "daily cap" in rec.handle({"alerts": [old, waiting]}, inline=True)[1]
    clock.t += 86400
    rec = receiver(tmp_path, clock, cap=1)
    assert rec.handle({"alerts": [old]}, inline=True)[0] == "skip" and rec.gate.today == 0
    assert rec.handle({"alerts": [waiting]}, inline=True)[0] == "start"
    assert rec.gate.today == 1


def test_one_key_cannot_be_both_firing_and_resolved_in_a_notification(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock)
    a = alert(start=ar.utc(clock.t))
    with pytest.raises(ValueError, match="conflicting states"):
        rec.handle({"alerts": [a, resolved(a, ar.utc(clock.t))]}, inline=True)
    assert rec.gate.today == 0 and not rec.events_since()
    assert rec.handle({"alerts": [a]}, inline=True)[0] == "start"


def test_same_second_different_incidents_cannot_overwrite_and_budget_survives_restart(tmp_path):
    clock = Clock()
    rec = receiver(tmp_path, clock, cap=2)
    a1, a2 = alert(), alert(fp="fp2")
    _, inc1 = rec.handle({"alerts": [a1]}, inline=True)
    rec.handle({"alerts": [resolved(a1, ar.utc(clock.t))]}, inline=True)
    rec = receiver(tmp_path, clock, cap=2)
    _, inc2 = rec.handle({"alerts": [a2]}, inline=True)
    assert inc1 != inc2
    for inc, original in [(inc1, a1), (inc2, a2)]:
        data = json.loads((tmp_path / inc / "incident.json").read_text(encoding="utf-8"))
        assert data["alerts"][0]["fingerprint"] == original["fingerprint"]
    rec.handle({"alerts": [resolved(a2, ar.utc(clock.t))]}, inline=True)
    rec = receiver(tmp_path, clock, cap=2)
    assert "daily cap" in rec.handle({"alerts": [alert(fp="new")]}, inline=True)[1]
    clock.t += 86400
    assert rec.gate.status()["today"] == 0
    clock.t -= 86400
    assert rec.handle({"alerts": [alert(fp="new")]}, inline=True)[0] == "skip"
    clock.t += 86400
    assert rec.handle({"alerts": [alert(fp="new")]}, inline=True)[0] == "start"


@pytest.mark.parametrize("tail", [b'{"event": "fin', b'{"message": "\xe7\x94', b""])
def test_crash_before_finish_or_inside_partial_json_no_rebill(tmp_path, tail):
    clock = Clock()
    start = {"time": ar.utc(clock.t), "event": "start", "keys": [ar.alert_key(alert())],
             "incident": "old", "firing": [ar.alert_key(alert())]}
    line = json.dumps(start).encode()
    (tmp_path / "events.jsonl").write_bytes(line + (b"\n" + tail if tail else b""))
    for _ in range(2):
        rec = receiver(tmp_path, clock, lambda *_: pytest.fail("replayed a charged call"), cap=1)
        assert rec.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
        assert rec.gate.today == 1 and not rec.gate.running
        assert [e["event"] for e in rec.events_since()].count("interrupted") == 1
    tails = [p.read_bytes() for p in tmp_path.glob("events.torn-*")]
    assert tails == ([tail] if tail else [])


@pytest.mark.parametrize("corrupt", [b'{"ev', b'{"event":"start"}', b"[]", b'{"event":"start","time":"bad","keys":["k"],"incident":"x"}'])
def test_complete_corrupt_journal_row_is_not_silently_discarded(tmp_path, corrupt):
    path = tmp_path / "events.jsonl"
    path.write_bytes(corrupt + b"\n")
    with pytest.raises(ValueError, match="events.jsonl"):
        receiver(tmp_path, Clock())
    assert path.read_bytes() == corrupt + b"\n"


def test_failed_start_journal_sync_blocks_model_and_stops_appends(tmp_path, monkeypatch):
    clock = Clock()
    calls = []
    rec = receiver(tmp_path, clock, lambda *_: calls.append(True), cap=1)

    def disk_full(_fd):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(ar.os, "fsync", disk_full)
        with pytest.raises(OSError, match="disk full"):
            rec.handle({"alerts": [alert()]}, inline=True)
    assert not calls and rec.gate.running is None and rec.journal_failed
    with pytest.raises(OSError, match="journal"):
        rec.handle({"alerts": [alert(fp="again")]}, inline=True)
    # Despite fsync failure a complete row can survive. Count it conservatively.
    restored = receiver(tmp_path, clock, lambda *_: calls.append(True), cap=1)
    assert restored.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert not calls and restored.gate.today == 1


@pytest.mark.parametrize("broken", ["report.md", "incident.json"])
@pytest.mark.parametrize("record_only", [True, False])
def test_artifact_replace_failure_releases_gate_and_next_incident_works(tmp_path, monkeypatch, broken, record_only):
    clock = Clock()
    response = {"analysis": ANSWER, "metadata": {"costs": {"total_tokens": 37}}}
    rec = receiver(tmp_path, clock, None if record_only else lambda *_: response)
    replace = ar.os.replace

    def fail_publish(old, new):
        if new.name == broken:
            raise PermissionError("protected path must not leak")
        replace(old, new)

    with monkeypatch.context() as patch:
        patch.setattr(ar.os, "replace", fail_publish)
        _, inc = rec.handle({"alerts": [alert()]}, inline=True)
    assert rec.gate.running is None and not rec.journal_failed
    finish = rec.events_since()[-1]
    assert not finish["root_causes"]
    if not record_only:
        assert finish["usage"]["total_tokens"] == 37
    error = finish["error"]
    assert "PermissionError" in error and "protected path" not in error
    assert {p.name for p in (tmp_path / inc).iterdir()} == ({"incident.json"} if broken == "report.md" else set())
    rec.handle({"alerts": [resolved(alert(), ar.utc(clock.t))]}, inline=True)
    assert rec.handle({"alerts": [alert(fp="new")]}, inline=True)[0] == "start"
    assert rec.events_since()[-1]["error"] is None


def test_worker_start_failure_releases_gate_without_retry_or_charge(tmp_path, monkeypatch):
    rec = receiver(tmp_path, Clock(), lambda *_: pytest.fail("model invoked"))

    def fail_start(_thread):
        raise RuntimeError("thread exhausted")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail_start)
        with pytest.raises(OSError, match="worker unavailable"):
            rec.handle({"alerts": [alert()]})
    assert rec.gate.running is None and rec.gate.today == 1
    assert rec.events_since()[-1]["error"] == "worker: RuntimeError"
    assert rec.handle({"alerts": [alert()]}, inline=True)[0] == "skip"


@pytest.mark.parametrize("bad", [None, {}, {"analysis": []}, {"analysis": ANSWER, "metadata": "bad"},
                                  {"analysis": ANSWER, "tool_calls": 1},
                                  {"analysis": '```json\n{"root_causes": [42]}\n```'}])
def test_invalid_model_response_does_not_poison_future_calls(tmp_path, bad):
    rec = receiver(tmp_path, Clock(), lambda *_: bad)
    _, inc = rec.handle({"alerts": [alert()]}, inline=True)
    assert rec.gate.running is None and rec.events_since()[-1]["error"]
    assert "## 出错" in (tmp_path / inc / "report.md").read_text(encoding="utf-8")


def test_http_rejects_bad_webhook_and_exposes_journal_failure(tmp_path):
    rec = receiver(tmp_path, Clock())
    with ThreadingHTTPServer(("127.0.0.1", 0), ar.make_handler(rec)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        def send(path, data=None, size=None):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            headers = {"Content-Length": str(size)} if size else {}
            conn.request("GET" if data is None else "POST", path, body=data, headers=headers)
            response = conn.getresponse()
            body = json.loads(response.read())
            conn.close()
            return response.status, body

        try:
            for data in [b"[]", b'{"alerts":[null]}', b'{"alerts":[{"status":"invalid"}]}', b"\xff"]:
                assert send("/alertmanager", data)[0] == 400
            assert send("/alertmanager", b"x", -1)[0] == 400
            assert send("/alertmanager", b"x", ar.MAX_WEBHOOK_BYTES + 1)[0] == 413
            assert rec.gate.today == 0 and not rec.events_since()
            rec.journal_failed = True
            assert send("/healthz")[0] == 503
            assert send("/status")[1]["journal_failed"] is True
            assert send("/alertmanager", json.dumps({"alerts": [alert()]}).encode())[0] == 503
        finally:
            server.shutdown()
            thread.join()


def test_stdout_pipe_failure_does_not_interrupt_durable_events(tmp_path, monkeypatch):
    def closed_pipe(*_args, **_kwargs):
        raise BrokenPipeError

    rec = receiver(tmp_path, Clock())
    monkeypatch.setattr(ar, "print", closed_pipe, raising=False)
    assert rec.handle({"alerts": [alert()]}, inline=True)[0] == "start"
    assert [event["event"] for event in rec.events_since()] == ["start", "finish"]
    assert rec.gate.running is None and not rec.journal_failed


def test_finish_write_failure_does_not_reissue_paid_call(tmp_path, monkeypatch):
    clock = Clock()
    calls = []

    def chat(*_):
        calls.append(True)
        return {"analysis": ANSWER}

    rec = receiver(tmp_path, clock, chat)
    write = rec.log

    def fail_finish(event, **fields):
        if event == "finish":
            raise OSError("disk full")
        write(event, **fields)

    monkeypatch.setattr(rec, "log", fail_finish)
    rec.handle({"alerts": [alert()]}, inline=True)
    assert rec.journal_failed and rec.gate.running is None
    replay = receiver(tmp_path, clock, chat)
    assert replay.events_since()[-1]["event"] == "interrupted"
    assert replay.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert calls == [True]


def test_start_timestamp_and_cap_use_same_utc_day(tmp_path, monkeypatch):
    clock = Clock(ar.parse_ts("2026-12-09T23:59:59Z"))
    rec = receiver(tmp_path, clock, cap=1)
    write = rec.log

    def delay_until_next_day(event, **fields):
        if event == "start":
            clock.t += 2
        write(event, **fields)

    monkeypatch.setattr(rec, "log", delay_until_next_day)
    rec.handle({"alerts": [alert()]}, inline=True)
    assert rec.events_since()[0]["time"] == "2026-12-09T23:59:59Z"
    assert rec.gate.status()["today"] == receiver(tmp_path, clock, cap=1).gate.status()["today"] == 0


@pytest.mark.parametrize("started", [True, False])
def test_mixed_notification_first_durable_row_preserves_resolved_identities(tmp_path, monkeypatch, started):
    clock = Clock()
    rec = receiver(tmp_path, clock)
    old, active = alert(fp="old"), alert(fp="active")
    if started:
        rec.handle({"alerts": [old]}, inline=True)
    write = rec.log

    def stop_between_rows(kind, **fields):
        if kind == "resolved":
            raise OSError("crash before second row")
        write(kind, **fields)

    monkeypatch.setattr(rec, "log", stop_between_rows)
    with pytest.raises(OSError, match="crash"):
        rec.handle({"alerts": [active, resolved(old, ar.utc(clock.t))]}, inline=True)
    last = rec.events_since()[-1]
    assert last["event"] == ("skip" if started else "start")
    assert last["resolved_keys"] == [ar.alert_key(old)]
    restored = receiver(tmp_path, clock)
    assert restored.handle({"alerts": [old]}, inline=True)[0] == "skip"
    assert restored.gate.firing == {ar.alert_key(active)}
    assert restored.gate.today == 1
