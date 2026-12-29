"""Exercise the exact isolated MCP entry point, including exhausted and invalid requests."""

import json
import subprocess
import sys

import pytest

from scripts import readiness_priority as t


def run(folder, requests):
    value = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(t.READER), str(folder)],
        input="".join(t.h.encode(r) + "\n" for r in requests).encode(),
        capture_output=True,
        timeout=10,
        check=True,
    )
    return [json.loads(row)["result"] for row in value.stdout.splitlines()]


def request(n):
    return {
        "method": "tools/call",
        "id": n,
        "params": {"name": "receipt", "arguments": {"issued": n}},
    }


def test_one_even_across_processes(tmp_path):
    t.h.put(tmp_path / "library.json", t.reader.MODE)
    pages = ["first", "second"]
    t.h.put(tmp_path / "replies.json", pages)
    tool, reply = run(tmp_path, [{"method": "tools/list", "id": 0}, request(2)])
    assert tool["tools"] == [t.reader.protocol().TOOL]
    assert "只有一次" in tool["tools"][0]["description"]
    assert not reply["isError"] and reply["content"][0]["text"] == "second"
    denied = run(tmp_path, [request(1)])[0]
    assert (
        denied["isError"]
        and denied["content"][0]["text"] == "Receipt budget exhausted."
    )
    calls = []
    for n, r in ((2, reply), (1, denied)):
        pos = 2 + 3 * len(calls)
        row = {"issued": n, "start": pos, "end": pos + 1, "batch": pos, "ok": False}
        item = {
            "result": {"content": r["content"]},
            "status": "failed" if r["isError"] else "completed",
        }
        calls.append((row, {"issued": n}, item))
    assert [r["ok"] for r in t.sessions._verify(tmp_path, calls, pages, budget=1)] == [
        True,
        False,
    ]
    with pytest.raises(ValueError):
        t.sessions._verify(tmp_path, calls, pages)


def test_denial_consumes_opportunity(tmp_path):
    t.h.put(tmp_path / "library.json", t.reader.MODE)
    t.h.put(tmp_path / "replies.json", ["first", "second"])
    a, b = run(tmp_path, [request(3), request(2)])
    assert a["isError"] and b["isError"]
    assert t.h.get(tmp_path / "2.json")["text"] == "Receipt budget exhausted."


def test_prompt_matching():
    jobs, data, sign = t.prepare()
    assert sign == "d3f447cf78dffbc87b10e989e1722684a7792170bdfa2f8378c68a49313d4823"
    base = {}
    for k, (i, a, m) in jobs.items():
        prompt = data[k]["input"]["prompt"]
        assert not any(page in prompt for page in data[k]["replies"])
        assert "26000" not in prompt and "不调用工具" not in prompt
        neutral = prompt.replace(t.PRIORITIES[a], "")
        assert base.setdefault((i, m), neutral) == neutral
        assert data[k]["schema"] == t.t.CONT
    assert len(jobs) == 24 and len(base) == 8
