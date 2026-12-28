"""No incident labels, cluster, or model access in protocol tests."""

import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from triage import incident_reader as r

A = {"stage": "findings", "text": "有拒绝记录。"}
B = {"stage": "report", "text": "诊断报告\n{}"}
COMMAND = {"command": "pods"}


def source():
    return {
        "namespace": "test-ns",
        "start": "2026-01-01T00:00:01Z",
        "cut": "2026-01-01T00:01:00Z",
        "ticket": "请核查",
        "resources": {kind: [] for kind in r.view._KINDS},
        "logs": {},
    }


def test_budget_and_embargo():
    history = []

    def ask(tool, args, ms=5):
        ok, body = r.reply(source(), history, tool, args, ms)
        history.append(r.receipt(history, tool, args, ms, ok, body))
        return ok, body

    assert ask("handoff", B)[0] is False
    assert ask("inspect", {})[0] is False
    assert ask("handoff", A)[0]
    assert not ask("handoff", A)[0]
    for _ in range(31):
        assert ask("inspect", COMMAND) == (True, "(no rows)")
    assert not ask("inspect", COMMAND)[0]
    assert all(
        row["sha256"] != r.hashlib.sha256(r.CHECK.encode()).hexdigest()
        for row in history
    )
    assert ask("handoff", B, r.REPORT_MS) == (True, r.CHECK)
    assert not ask("handoff", B, r.REPORT_MS)[0]


@pytest.mark.parametrize("bad", ["", " ", "\x00", "x" * 50001, True, 55, [], {}])
def test_bad_handoff(bad):
    assert not r.reply(source(), [], "handoff", {**A, "text": bad}, 0)[0]


def test_deadline():
    for tool, args in (("inspect", COMMAND), ("handoff", A)):
        assert not r.reply(source(), [], tool, args, r.REPORT_MS + 1)[0]
        with pytest.raises(ValueError):
            r.reply(source(), [], tool, args, -1)


def test_reader(tmp_path):
    (tmp_path / "source.json").write_text(json.dumps(source()))
    (tmp_path / "clock.json").write_text(json.dumps({"start_ns": time.monotonic_ns()}))

    def run(calls):
        req = [{"method": "initialize"}, {"method": "tools/list"}]
        req.extend(
            {"method": "tools/call", "params": {"name": name, "arguments": args}}
            for name, args in calls
        )
        payload = "".join(json.dumps({"id": n, **x}) + "\n" for n, x in enumerate(req))
        cp = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-S",
                str(Path(r.__file__).resolve()),
                str(tmp_path),
            ],
            cwd=tmp_path,
            capture_output=True,
            input=payload.encode(),
            timeout=8,
            check=True,
        )
        return [json.loads(s)["result"] for s in cp.stdout.splitlines()]

    out = run([("inspect", COMMAND), ("handoff", A)])
    assert out[1]["tools"] == [r.view.INSPECT, r.HANDOFF]
    assert not out[-1]["isError"]
    assert r.CHECK not in str(out)
    again = run([("inspect", COMMAND), ("handoff", B), ("inspect", COMMAND)])
    assert again[-2]["content"][0]["text"] == r.CHECK
    assert again[-1]["isError"]
    history = list(r.replay(tmp_path, source()))
    assert history[1][0]["arguments"] == A
    assert history[3][0]["arguments"] == B
    assert len(history) == 5
    path = tmp_path / "1.json"
    obj = json.loads(path.read_text())
    obj["size"] += 1
    path.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        list(r.replay(tmp_path, source()))
