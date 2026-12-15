"""Screening must never occupy the paid-investigation gate or expose reports to a reviewer."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from test_alert_receiver import OBS, Clock, alert, ar

from scripts import trajectory_review as batch

SOURCE = Path(__file__).resolve().parents[1] / "results/alert_triage/sop-lab-3/20261209-015248-BoutiqueSlowRequests/incident.json"


def receiver(out, calls, enabled=True, record_only=False):
    clock = Clock()

    def fake_chat(*_):
        calls.append(True)
        return json.loads(SOURCE.read_bytes())

    return ar.Receiver("lab", out, ar.Gate(900, 30, clock), lambda _: OBS,
                       None if record_only else fake_chat, "SYSTEM", clock, offline_review=enabled)


@pytest.mark.parametrize("enabled,record_only", [(False, False), (True, True), (True, False)])
def test_receiver_review_is_local_opt_in_and_not_a_second_investigation(tmp_path, enabled, record_only):
    calls = []
    rx = receiver(tmp_path, calls, enabled, record_only)
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / name
    assert len(calls) == int(not record_only)
    assert (folder / "incident.json").is_file() and (folder / "report.md").is_file()
    if enabled and not record_only:
        assert batch.publish_incident(folder) == "exists"
        packet, = (folder / "review/packets").glob("*.json")
        trace = json.loads(packet.read_bytes())["trace"]
        assert len(trace["events"]) == 36
        assert "conversation_history" not in packet.read_text(encoding="utf8")
    else:
        assert not (folder / "review").exists()


def test_receiver_export_failure_does_not_retry_or_rewrite_records(tmp_path, monkeypatch, capsys):
    calls = []
    rx = receiver(tmp_path, calls)

    def fail(folder):
        assert not rx.gate.running
        assert (folder / "report.md").is_file()
        raise OSError("sensitive message")

    monkeypatch.setattr(batch, "publish_incident", fail)
    _, name = rx.handle({"alerts": [alert()]}, inline=True)
    assert "error" not in json.loads((tmp_path / name / "incident.json").read_bytes())
    assert rx.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert len(calls) == 1
    err = capsys.readouterr().err
    assert "OSError" in err and "sensitive" not in err


def test_atomic_competing_publishers(tmp_path):
    (tmp_path / "incident.json").write_bytes(SOURCE.read_bytes())
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(batch.publish_incident, [tmp_path] * 2)) == ["exists", "published"]
    assert len(list((tmp_path / "review/packets").glob("*.json"))) == 1
    assert not list(tmp_path.glob(".review-*"))
