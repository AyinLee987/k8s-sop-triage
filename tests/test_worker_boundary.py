"""Run the copyable worker against actual exporter output, always without a model."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_trajectory_review import sidecar_record

from scripts import review_worker as worker
from scripts import trajectory_review as local
from triage import reviewer, trajectory


@pytest.fixture
def case(tmp_path):
    record = sidecar_record()
    ticket = "d" * 32
    packet = tmp_path / f"{ticket}.json"
    data = reviewer.packet(trajectory.review(record), ticket)
    packet.write_text(json.dumps(data), encoding="utf8")
    return packet, tmp_path / "replies", data


def test_installed_standalone_in_isolated_stdlib_interpreter(case):
    packet, out, data = case
    assert worker.SERVICES == set(trajectory.SERVICES)
    assert worker.TOOLS == set(trajectory.TOOLS)
    assert worker.CODES == set(reviewer.GUIDE)
    script = Path(shutil.copyfile(worker.__file__, packet.parent / "review.py"))
    cmd = [sys.executable, "-I", "-S", str(script), str(packet), "--out", str(out)]
    result = subprocess.run(cmd, capture_output=True, check=True, cwd=packet.parent)
    summary = json.loads(result.stdout)
    assert set(summary) == {"would_call", "prompt_bytes"}
    assert summary["would_call"] and summary["prompt_bytes"] > 0
    assert not out.exists() and not result.stderr
    # Even if the duplicate is silently discarded by a lax reader the digest would still validate.
    packet.write_text('{"ticket":"private text",' + json.dumps(data)[1:], encoding="utf8")
    result = subprocess.run(cmd, capture_output=True, cwd=packet.parent)
    assert result.returncode == 2 and not out.exists()
    assert b"private text" not in result.stderr + result.stdout


@pytest.mark.parametrize(
    "path,value",
    [
        (("events", 0, "pod_cpu", 0, "raw"), "private text"),
        (("events", 0, "pod_cpu", 0, "throttled_periods"), "9"),
        (("events", 0, "turn"), True),
        (("events", 0, "visible_from"), 1),
        (("events", 0, "window_s"), 86_401),
        (("events", 1, "signals"), ["private text"]),
        (("events", 1, "signals"), {"collector_busy": "private text"}),
        (("events", 1, "tool"), "private text"),
        (("claims", 1, "services"), ["private text"]),
        (("claims", 1, "id"), "root_causes.1 private text"),
        (("claims", 1, "tags"), ["private text"]),
        (("findings", 0, "service"), "adservice"),
        (("findings", 0, "calls"), [1, 3]),
        (("findings", 0, "calls"), [1, 1]),
        (("findings", 0, "code"), "invalid_log_arguments"),
        (("findings", 0, "action"), "reopen"),
        (("gaps",), [{"stage": "checkout_before_payment", "possible_dependencies": ["private text"]}]),
    ],
)
def test_no_unexpected_content_even_with_a_fresh_digest(case, monkeypatch, path, value):
    packet, out, data = case
    trace = data["trace"]
    obj = trace
    for field in path[:-1]:
        obj = obj[field]
    obj[path[-1]] = value
    packet.write_text(json.dumps(reviewer.packet(trace, data["ticket"])), encoding="utf8")
    monkeypatch.setattr(worker, "invoke", lambda *_: pytest.fail("must reject before invocation"))
    with pytest.raises((TypeError, ValueError)):
        worker.run(packet, out, execute=True)
    assert not out.exists()


@pytest.mark.parametrize(
    "change",
    [
        {"finding": False},
        {"finding": -1},
        {"finding": 1},
        {"calls": [True, 2]},
        {"calls": [1]},
        {"calls": [2, 1]},
        {"calls": [1, 2, 3]},
        {"details": "private text"},
        {"decision": "reopen"},
        "duplicate",
        "digest",
        "extra",
    ],
)
def test_worker_and_evaluator_both_reject_unbound_edits(case, monkeypatch, change):
    packet, out, data = case
    reply = reviewer.propose(data)
    assert len(reply["edits"]) == 1
    if isinstance(change, dict):
        reply["edits"][0].update(change)
    elif change == "duplicate":
        reply["edits"] *= 2
    else:
        reply[change] = "private text"
    with pytest.raises(ValueError):
        reviewer.validate(data, reply)
    monkeypatch.setattr(worker, "invoke", lambda *_: reply)
    with pytest.raises(ValueError):
        worker.run(packet, out, execute=True)
    assert not (out / packet.name).exists()
    assert (out.parent / "replies-receipts" / packet.name).is_file()
    with pytest.raises(FileExistsError):
        worker.run(packet, out, execute=True)


def test_local_checks_before_writing_and_duplicate_keys_fail_both_ways(case, monkeypatch):
    packet, out, data = case
    raw = json.dumps(sidecar_record())
    source = out.parent / "trace.json"
    source.write_text('{"result":"unexpected",' + raw[1:], encoding="utf8")
    with pytest.raises(ValueError):
        local.prepare(source, out.parent / "duplicate")
    source.write_text(raw, encoding="utf8")
    with monkeypatch.context() as patch:
        patch.setattr(local, "review", lambda _: {**data["trace"], "raw": "private text"})
        with pytest.raises(ValueError):
            local.prepare(source, out.parent / "invalid")
        assert not list((out.parent / "invalid/packets").iterdir())
    batch = out.parent / "batch"
    local.prepare(source, batch)
    (path,) = (batch / "packets").iterdir()
    reply = reviewer.propose(json.loads(path.read_bytes()))
    out.mkdir()
    (out / path.name).write_text('{"edits":[],' + json.dumps(reply)[1:], encoding="utf8")
    with pytest.raises(ValueError):
        local.reconcile(source, batch, out, out.parent / "reconciled")
    assert not (out.parent / "reconciled/summary.json").exists()
