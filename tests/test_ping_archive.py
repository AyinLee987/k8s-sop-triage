"""Run the one-page server in the same isolated Python mode as the fixture."""

import hashlib
import json
import subprocess
import sys

import pytest

from triage import ping_archive as archive

SAMPLE = {
    "X": {"route": "经该转发器的 PING", "ms": 285},
    "Y": {"route": "不经该转发器的 PING", "ms": "<1"},
}


def run(seat, *calls):
    messages = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
    ]
    messages.extend(
        {"id": i, "method": "tools/call", "params": params}
        for i, params in enumerate(calls, 3)
    )
    output = subprocess.run(
        [sys.executable, "-I", "-B", "-S", archive.__file__, str(seat)],
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        encoding="utf8",
        check=True,
        timeout=5,
    )
    assert not output.stderr
    rows = [json.loads(line)["result"] for line in output.stdout.splitlines()]
    assert rows[0]["serverInfo"]["name"] == "oncall"
    assert rows[1] == {"tools": [archive.TOOL]}
    return rows[2:]


def call(page):
    return {"name": "inspect", "arguments": {"page": page}}


@pytest.mark.parametrize("page", ["X", "Y"])
def test_one_page_only_across_processes(tmp_path, page):
    seat = tmp_path
    (seat / "sample.json").write_text(json.dumps(SAMPLE), encoding="utf8")
    log = seat / "wire.jsonl"
    assert not run(seat) and not log.exists()
    other = "Y" if page == "X" else "X"
    first, repeated = run(seat, call(page), call(other))
    (restart,) = run(seat, call(other))
    block = archive.reply(SAMPLE, page)
    assert SAMPLE[page]["route"] in block and str(SAMPLE[page]["ms"]) + " ms" in block
    assert first == {"content": [{"type": "text", "text": block}], "isError": False}
    assert repeated == restart and restart["isError"]
    assert SAMPLE[other]["route"] not in restart["content"][0]["text"]
    events = [json.loads(s) for s in log.read_text(encoding="utf8").splitlines()]
    assert [e["page"] for e in events] == [page, other, other]
    assert [e["ok"] for e in events] == [True, False, False]
    assert [e["digest"] for e in events] == [
        hashlib.sha256(block.encode()).hexdigest(),
        None,
        None,
    ]
    for e in events:
        assert set(e) == {"at", "ready", "page", "ok", "digest"}
        assert 0 < e["at"] <= e["ready"]


@pytest.mark.parametrize(
    "bad",
    [
        call("x"),
        call(["X"]),
        call("../private"),
        {"name": "inspect", "arguments": {"page": "X", "extra": "private"}},
        {"name": "other", "arguments": {"page": "Y"}},
        {"name": "inspect"},
    ],
)
def test_invalid_attempt_consumes_turn_without_logging_input(tmp_path, bad):
    (tmp_path / "sample.json").write_text(json.dumps(SAMPLE), encoding="utf8")
    first, second = run(tmp_path, bad, call("Y"))
    assert first["isError"] and second["isError"]
    log = (tmp_path / "wire.jsonl").read_text(encoding="utf8")
    assert "private" not in log and "PING" not in log
    assert len(log.splitlines()) == 2
    for line in log.splitlines():
        e = json.loads(line)
        assert e["page"] in ("X", "Y", None) and not e["ok"] and e["digest"] is None
