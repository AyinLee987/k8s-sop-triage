"""Exercise the isolated reader over stdio with synthetic evidence only."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

READER = Path(__file__).resolve().parents[1] / "triage" / "harness_reader.py"


def _run(folder, *messages, success=True):
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(READER), str(folder)],
        check=False,
        input="".join(json.dumps(x) + "\n" for x in messages),
        capture_output=True,
        encoding="utf-8",
        timeout=10,
    )
    assert (proc.returncode == 0) is success
    assert folder.name not in proc.stdout + proc.stderr
    return [json.loads(line) for line in proc.stdout.splitlines()]


def _call(number, **args):
    return {
        "jsonrpc": "2.0",
        "id": number,
        "method": "tools/call",
        "params": {"name": "receipt", "arguments": args},
    }


def _record(folder, attempt):
    return json.loads((folder / f"{attempt}.json").read_text(encoding="utf-8"))


def test_reader_protocol_and_restart_budget(tmp_path):
    original = "原始回包\r\n第二行\n"
    src = tmp_path / "replies.json"
    src.write_text(json.dumps(["never sent", original, "第3份"]), encoding="utf-8")
    init, tools, reply = _run(
        tmp_path,
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        _call(3, issued=2),
    )
    assert init["result"]["protocolVersion"] == "2025-03-26"
    (tool,) = tools["result"]["tools"]
    assert tool["name"] == "receipt"
    assert tool["inputSchema"]["required"] == ["issued"]
    assert reply["result"]["content"] == [{"type": "text", "text": original}]
    assert _record(tmp_path, 1) == {"issued": 2, "ok": True, "text": original}
    second, denied = _run(tmp_path, _call(4, issued=3), _call(5, issued=1))
    assert second["result"]["content"][0]["text"] == "第3份"
    assert denied["result"]["isError"]
    assert "never sent" not in str(denied)
    assert _record(tmp_path, 3) == {
        "issued": 1,
        "ok": False,
        "text": denied["result"]["content"][0]["text"],
    }
    assert json.loads(src.read_text(encoding="utf-8")) == [
        "never sent",
        original,
        "第3份",
    ]


def test_reader_middle_cut_counts_marker(tmp_path):
    limit = "首" * 12_000
    long = "甲" * 6_000 + "隐藏" + "乙" * 6_000
    (tmp_path / "replies.json").write_text(json.dumps([limit, long]), encoding="utf-8")
    a, b = _run(tmp_path, _call(1, issued=1), _call(2, issued=2))
    assert a["result"]["content"][0]["text"] == limit
    text = b["result"]["content"][0]["text"]
    assert len(text) == 12_000 and "中段省略" in text and "隐藏" not in text
    assert text.startswith("甲" * 5_990) and text.endswith("乙" * 5_990)
    assert _record(tmp_path, 2)["text"] == text


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"issued": True},
        {"issued": -1},
        {"issued": 0},
        {"issued": 2},
        {"issued": "1"},
        {"issued": 1.0},
        {"issued": 1, "extra": "unexpected"},
    ],
)
def test_bad_calls_count_as_attempts(tmp_path, args):
    (tmp_path / "replies.json").write_text('["not exposed"]', encoding="utf-8")
    other = _call(2, issued=1)
    other["params"]["name"] = "other"
    output = _run(tmp_path, _call(1, **args), other, _call(3, issued=1))
    assert len(output) == 3 and "not exposed" not in str(output)
    for i, entry in enumerate(output, 1):
        assert entry["result"]["isError"]
        assert _record(tmp_path, i)["ok"] is False


def test_reader_input_errors_are_private(tmp_path):
    assert _run(tmp_path, success=False) == []
    (tmp_path / "replies.json").write_text("[null]", encoding="utf-8")
    assert _run(tmp_path, success=False) == []
