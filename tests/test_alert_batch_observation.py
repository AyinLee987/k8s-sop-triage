"""Alert coverage and user sample quality are independent. Synthetic input only."""

import json
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from scripts import alert_batch
from triage import kube, lifecycle, runner


def test_only_a_measured_fraction_is_exported():
    fields = alert_batch._observation_fields
    assert fields({"requests": 4, "share_slow": 0.25}) == {"share_slow": 0.25}
    for n, share in ((0, 0.0), (True, 1.0), (1, None), (1, True), (2, -1), (1, 1.1), (2, float("nan"))):
        assert fields({"requests": n, "share_slow": share}) == {
            "share_slow": None,
            "observation_error": "no_valid_sample",
        }
    invalid = {"requests": 32, "share_slow": 0.0, "observation_error": "inconsistent_frontend_window"}
    assert fields(invalid) == {"share_slow": None, "observation_error": "inconsistent_frontend_window"}
    assert "private" not in json.dumps(fields({**invalid, "observation_error": "private stderr"}))


def test_batch_exports_only_valid_samples_without_changing_alert_outcome(monkeypatch, tmp_path, capsys):
    # Use the real observe() for one valid row, the same row with a broken completion,
    # an empty window, and a failed fetch which returned partial output.
    fast = json.dumps(
        {"message": "request complete", "http.req.path": "/", "http.resp.status": 200, "http.resp.took_ms": 12}
    )
    fetch = Mock(
        side_effect=[
            kube.KubeResult(True, fast),
            kube.KubeResult(True, fast + '\n{"message":"request complete",'),
            kube.KubeResult(True, ""),
            kube.KubeResult(False, fast),
        ]
    )
    stamp = "2025-01-01T00:00:00Z"
    lab = Mock(ns="boutique", confirm_since=stamp, _run=fetch)
    lab.inject.return_value = stamp
    ids = ["fast", "partial", "empty", "failed"]
    scenarios = [{"id": sid, "app": "boutique", "answer": {}} for sid in ids]
    monkeypatch.setattr(sys, "argv", ["alert_batch.py", *ids, "--tag", "offline", "--hold", "0"])
    monkeypatch.setitem(
        sys.modules,
        "validate_injection",
        SimpleNamespace(
            cadvisor=Mock(return_value={}),
            record_throttling=Mock(),
            snapshot=Mock(return_value={}),
        ),
    )
    monkeypatch.setattr(runner, "load_dotenv", Mock())
    monkeypatch.setattr(runner, "cfg", lambda key: "fixture")
    monkeypatch.setattr(runner, "path_cfg", lambda key: None)
    monkeypatch.setattr(kube, "KubectlRunner", Mock())
    monkeypatch.setattr(lifecycle, "load_scenarios", lambda **kwargs: scenarios)
    monkeypatch.setattr(lifecycle, "make_lifecycle", lambda *args: lab)
    monkeypatch.setattr(alert_batch, "OUT", tmp_path)
    monkeypatch.setattr(alert_batch, "wait_quiet", lambda *args: 0)
    monkeypatch.setattr(alert_batch, "Poller", Mock())
    http = Mock(side_effect=[{"record_only": True}] + [[{"event": "start", "time": stamp}]] * len(ids))
    monkeypatch.setattr(alert_batch, "http_json", http)
    assert alert_batch.main() == 0
    assert fetch.call_count == lab.inject.call_count == lab.reset.call_count == len(ids)
    assert http.call_count == 1 + len(ids)

    folder = tmp_path / "offline"
    lines = (folder / "summary.jsonl").read_text(encoding="utf-8").splitlines()
    assert capsys.readouterr().out.splitlines()[-len(ids) :] == lines
    reasons = [None, "invalid_request_complete", "no_valid_sample", "frontend_logs_unavailable"]
    for sid, line, reason in zip(ids, lines, reasons, strict=True):
        expected = {
            "scenario": sid,
            "cluster": "fixture",
            "verdict": "triggered",
            "first_trigger_s": 0,
            "alerts": {},
            "share_slow": 0.0,
            "confirmed": True,
            "error": None,
        }
        if reason:
            expected.update(share_slow=None, observation_error=reason)
        assert json.loads(line) == expected
    detail = json.loads((folder / "partial@fixture.json").read_text(encoding="utf-8"))
    assert detail["user_side"]["share_slow"] == 0.0 and detail["user_side"]["invalid_requests"] == 1
