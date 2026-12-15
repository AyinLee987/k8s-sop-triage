"""Screening must never occupy the paid-investigation gate or expose reports to a reviewer."""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_alert_receiver import OBS, Clock, alert, ar

from scripts import trajectory_review as batch

def response():
    analysis = json.dumps({"root_causes": [{"object": "cartservice", "cause": "slow"}]})
    tool = "fetch_pod_logs"
    request = {"id": "local", "function": {"name": tool, "arguments": "{}"}}
    return {
        "analysis": analysis,
        "metadata": {"costs": {"total_tokens": 37}},
        "tool_calls": [{"tool_name": tool, "tool_call_id": "local", "result": {"status": "success"}}],
        "conversation_history": [
            {"role": "assistant", "tool_calls": [request]},
            {"role": "tool", "tool_call_id": "local", "content": "PRIVATE"},
            {"role": "assistant", "content": analysis},
        ],
    }


def receiver(out, calls, enabled=True, record_only=False):
    clock = Clock()

    def fake_chat(*_):
        calls.append(True)
        return response()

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
        assert len(trace["events"]) == 1 and trace["state"] == "no_flags"
        assert "PRIVATE" not in packet.read_text(encoding="utf8")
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
    (tmp_path / "incident.json").write_text(json.dumps(dict(response(), finished_at="now")), encoding="utf8")
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(batch.publish_incident, [tmp_path] * 2)) == ["exists", "published"]
    assert len(list((tmp_path / "review/packets").glob("*.json"))) == 1
    assert not list(tmp_path.glob(".review-*"))


@pytest.mark.parametrize("marker", [{"error": 0}, {"error": {}}, {"error": []}, {"finish_reason": "length"}])
def test_unreliable_incident_is_never_promoted_to_a_candidate(tmp_path, marker):
    from triage.trajectory import parse_report, review

    raw = response()
    current = {**raw, "finished_at": "now", **marker}
    (tmp_path / "incident.json").write_text(json.dumps(current), encoding="utf8")
    assert batch.publish_incident(tmp_path) == "skipped"
    assert not (tmp_path / "review").exists()
    report = json.loads(raw["analysis"])
    wrapped = {**report, **marker}
    for record in (current, {"answer": wrapped}, {"result": json.dumps(wrapped), "answer": report}):
        assert parse_report(record) is None
        result = review(record)
        assert result["state"] == "abstain" and not result["claims"]
        assert "run_error" in {item["code"] for item in result["findings"]}


@pytest.mark.parametrize("marker", [None, False, ""])
def test_previous_tool_failure_does_not_invalidate_the_final_response(marker):
    from triage.trajectory import parse_report, review

    raw = dict(response(), finish_reason="stop", error=marker)
    raw["tool_calls"][0]["result"] = {"status": "error", "error": "not the final response"}
    assert parse_report(raw) == json.loads(raw["analysis"])
    assert review(raw)["state"] != "abstain"
