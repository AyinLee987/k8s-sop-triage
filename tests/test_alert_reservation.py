"""Reserve an output directory before charging. Test the webhook retry path on loopback."""

import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread

import pytest
from test_alert_receiver import Clock, alert, ar, receiver, resolved
from test_alert_review import response


def refuse(incident):
    raise PermissionError("private path " + incident)


def test_name_occupied_only_at_reservation(tmp_path, monkeypatch):
    rx = receiver(tmp_path, Clock())
    attempts = []
    reserve = rx._reserve

    def competing(incident):
        if not attempts:
            folder = tmp_path / incident
            folder.mkdir()
            (folder / "report.md").write_bytes(b"original")
        attempts.append(incident)
        reserve(incident)

    monkeypatch.setattr(rx, "_reserve", competing)
    decision, name = rx.handle({"alerts": [alert()]}, inline=True)
    assert decision == "start" and name == attempts[0] + "-2"
    assert (tmp_path / attempts[0] / "report.md").read_bytes() == b"original"
    assert len(attempts) == 2 and rx.gate.today == 1
    assert {e["incident"] for e in rx.events_since()} == {name}


def test_resolutions_survive_a_failed_reservation_and_restart(tmp_path, monkeypatch):
    clock = Clock()
    calls = []

    def chat(*_):
        calls.append(True)
        return response()

    rx = receiver(tmp_path, clock, chat, cap=2)
    previous = alert(start=ar.utc(clock() - 120))
    fresh = alert(fp="another", start=ar.utc(clock() - 10))
    assert rx.handle({"alerts": [previous]}, inline=True)[0] == "start"
    recovery = resolved(previous, ar.utc(clock() - 30))
    mixed = {"alerts": [recovery, fresh]}
    monkeypatch.setattr(rx, "_reserve", refuse)
    with pytest.raises(OSError, match="directory unavailable"):
        rx.handle(mixed, inline=True)
    assert not rx.journal_failed and rx.gate.today == 1 and not rx.gate.running
    assert ar.alert_key(fresh) not in rx.gate.seen
    a, b = rx.events_since()[-2:]
    assert (a["event"], a["keys"], a["resolved_keys"]) == ("skip", [], [ar.alert_key(previous)])
    assert b["event"] == "resolved"
    assert "private path" not in rx.events.read_text(encoding="utf8")
    rx = receiver(tmp_path, clock, chat, cap=2)
    assert rx.gate.today == 1 and ar.alert_key(previous) in rx.gate.resolved_keys
    assert rx.handle(mixed, inline=True)[0] == "start"
    assert rx.handle(mixed, inline=True)[0] == "skip"
    assert calls == [True, True] and rx.gate.today == 2


def test_webhook_returns_503_then_allows_retry_without_restarting(tmp_path, monkeypatch):
    rx = receiver(tmp_path, Clock(), cap=1)
    with monkeypatch.context() as patch:
        patch.setattr(rx, "_reserve", refuse)
        with ThreadingHTTPServer(("127.0.0.1", 0), ar.make_handler(rx)) as server:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
            worker.start()
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("POST", "/alertmanager", body=json.dumps({"alerts": [alert()]}))
                resp = conn.getresponse()
                assert resp.status == 503 and b"private" not in resp.read()
            finally:
                conn.close()
                server.shutdown()
                worker.join(timeout=3)
    assert rx.gate.today == 0 and not rx.gate.seen and not rx.journal_failed
    assert rx.handle({"alerts": [alert()]}, inline=True)[0] == "start"
    assert rx.gate.today == 1
