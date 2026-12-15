"""The standalone VM wrapper and the evaluator meet only at the file protocol."""

import json
import subprocess
from pathlib import Path

import pytest
from test_trajectory_review import sidecar_record

from scripts import review_worker as worker
from scripts.trajectory_review import prepare, reconcile
from triage.reviewer import propose

SOURCE = Path(__file__).resolve().parents[1] / "results/holmes_batch/v4-learn-S0"


def setup_run(tmp_path, name):
    if name == "synthetic":
        src = tmp_path / "FL04-r2.json"
        src.write_text(json.dumps(sidecar_record()), encoding="utf8")
    else:
        src = SOURCE / f"{name}.json"
    batch, replies = tmp_path / "review", tmp_path / "responses"
    prepare(src, batch)
    (path,) = (batch / "packets").iterdir()
    return src, batch, replies, path


def test_noninteractive_review_uses_stdin_and_no_api_keys(tmp_path, monkeypatch):
    src, batch, replies, path = setup_run(tmp_path, "synthetic")
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        assert cmd[:2] == ["codex", "exec"]
        assert cmd[-1] == "-" and "--ephemeral" in cmd and "--ignore-user-config" in cmd
        assert cmd[cmd.index("--sandbox") + 1] == "read-only"
        assert "OPENAI_API_KEY" not in kw["env"] and "KUBECONFIG" not in kw["env"]
        assert kw["input"].endswith(json.dumps(task, separators=(",", ":")).encode())
        assert not any(x in kw["input"] for x in (b"FL04", b"reasoning_content", b"api-key"))
        assert kw["check"] and kw["timeout"] == 30
        assert kw["cwd"] != path.parent and not (kw["cwd"] / ".git").exists()
        assert json.loads(Path(cmd[cmd.index("--output-schema") + 1]).read_bytes()) == worker.SCHEMA
        Path(cmd[cmd.index("--output-last-message") + 1]).write_text(json.dumps(propose(task)), encoding="utf8")

    task = json.loads(path.read_bytes())
    monkeypatch.setenv("OPENAI_API_KEY", "api-key")
    monkeypatch.setenv("KUBECONFIG", "sensitive")
    monkeypatch.setattr(worker.subprocess, "run", fake)
    assert worker.run(path, replies)["would_call"] and not replies.exists() and not calls
    assert worker.run(path, replies, True, 30) == {"model_requested": True, "edits_received": 1}
    assert reconcile(src, batch, replies, tmp_path / "checked")["proposed"] == 1
    assert json.loads((tmp_path / "checked" / path.name).read_bytes())["packet_digest"] == task["digest"]
    assert json.loads((batch / "local" / path.stem / "candidate.json").read_bytes())["packet_digest"] == task["digest"]
    with pytest.raises(FileExistsError):
        worker.run(path, replies, True)
    assert len(calls) == 1


@pytest.mark.parametrize("name", ["FL05-r2", "FL03-r2", "FL10-r3"])
def test_abstain_check_only_and_no_flags_are_free(name, tmp_path, monkeypatch):
    src, batch, replies, path = setup_run(tmp_path, name)
    monkeypatch.setattr(worker, "invoke", lambda *_: pytest.fail("unexpected model request"))
    assert not worker.run(path, replies)["would_call"]
    assert worker.run(path, replies, True) == {"model_requested": False, "edits_received": 0}
    assert reconcile(src, batch, replies, tmp_path / "checked")["proposed"] == 0


def test_timeout_reserves_once_and_corrupt_packet_does_not_call(tmp_path, monkeypatch):
    _, _, replies, path = setup_run(tmp_path, "synthetic")
    calls = []

    def timeout(*_):
        calls.append(1)
        raise subprocess.TimeoutExpired("codex", 1)

    monkeypatch.setattr(worker, "invoke", timeout)
    with pytest.raises(subprocess.TimeoutExpired):
        worker.run(path, replies, True)
    assert not (replies / path.name).exists()
    with pytest.raises(FileExistsError):
        worker.run(path, replies, True)
    data = json.loads(path.read_bytes())
    data["trace"]["extra"] = "tamper"
    path.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="checksum"):
        worker.run(path, replies, True)
    assert calls == [1]
