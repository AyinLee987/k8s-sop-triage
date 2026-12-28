"""Check the handoff adapter with synthetic replies and the real stdio loop."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import product

import pytest

from triage import majority_receipt as reader
from triage import nested_receipt

FIRST, SECOND = "ab" * 8, "43" * 8
REPLIES = [
    {"ticket": FIRST, "text": "第二屏\r\n" + SECOND},
    {"ticket": SECOND, "text": "复核问题"},
]


def _args(n, **changes):
    return {
        "issued": n,
        "ticket": REPLIES[n - 1]["ticket"],
        "server": "转交",
        "remainder": "续查",
        **changes,
    }


def _call(n, **changes):
    return {"name": "receipt", "arguments": _args(n, **changes)}


def test_adapter_keeps_original_protocol_isolated():
    original = {
        "issued": 1,
        "ticket": FIRST,
        "catalog": "长",
        "local": "短",
        "outside": "未定",
    }
    assert nested_receipt.validate(original, FIRST, 1)
    assert not nested_receipt.validate(_args(1), FIRST, 1)
    assert not reader.validate(original, FIRST, 1)
    assert reader.TOOL is not nested_receipt.TOOL
    schema = reader.TOOL["inputSchema"]
    before = nested_receipt.TOOL["inputSchema"]
    assert set(before["properties"]) == set(before["required"]) == set(original)
    assert set(schema["properties"]) == set(schema["required"]) == set(_args(1))
    assert schema["additionalProperties"] is False
    for key in ("issued", "ticket"):
        assert schema["properties"][key] == before["properties"][key]
        assert schema["properties"][key] is not before["properties"][key]
    for key in ("server", "remainder"):
        assert schema["properties"][key] == {
            "type": "string",
            "enum": ["转交", "不转", "续查"],
        }


@pytest.mark.parametrize(
    ("n", "server", "remainder"),
    list(product((1, 2), ("转交", "不转", "续查"), ("转交", "不转", "续查"))),
)
def test_accept_all_actions(n, server, remainder):
    assert reader.validate(
        _args(n, server=server, remainder=remainder), REPLIES[n - 1]["ticket"], n
    )


@pytest.mark.parametrize(
    "change",
    [
        {"issued": True},
        {"issued": 1.0},
        {"ticket": SECOND},
        {"server": "取"},
        {"remainder": "未定"},
        {"reason": "x"},
        {"server": ["转交"]},
        {"remainder": None},
    ],
)
def test_invalid_registration_locks_both_steps(tmp_path, change):
    for order, params in enumerate((_call(1, **change), _call(2), _call(1)), 1):
        response = reader.receipt(tmp_path, REPLIES, params)
        assert response == {
            "content": [{"type": "text", "text": reader.DENIED}],
            "isError": True,
        }
        assert not _log(tmp_path, order)["ok"]


def _log(folder, n):
    return json.loads((folder / f"{n}.json").read_text(encoding="utf8"))


def _stdio(folder, method, params=None):
    request = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", reader.__file__, str(folder)],
        cwd=folder,
        input=json.dumps(request) + "\n",
        capture_output=True,
        encoding="utf8",
        check=True,
        timeout=10,
    )
    assert not result.stderr
    return json.loads(result.stdout)["result"]


def test_isolated_cli_across_restarts_and_concurrent_calls(tmp_path):
    (tmp_path / "replies.json").write_text(json.dumps(REPLIES), encoding="utf8")
    # The archive's own directory must not be searched for protocol code.
    (tmp_path / "nested_receipt.py").write_text("raise RuntimeError", encoding="utf8")
    tools = _stdio(tmp_path, "tools/list")
    assert tools == {"tools": [reader.TOOL]}
    assert all(word not in str(tools) for word in (FIRST, SECOND, "复核"))
    first = _stdio(tmp_path, "tools/call", _call(1))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: _stdio(tmp_path, "tools/call", _call(2)), range(2))
        )
    assert sorted(r["isError"] for r in results) == [False, True]
    second = next(r for r in results if not r["isError"])
    for n, response in enumerate((first, second), 1):
        text = REPLIES[n - 1]["text"]
        assert response == {
            "content": [{"type": "text", "text": text}],
            "isError": False,
        }
        assert _log(tmp_path, n) == {
            "issued": n,
            "text": text,
            "arguments": _args(n),
            "ok": True,
        }
    assert _log(tmp_path, 3)["text"] == reader.DENIED


def test_missing_sibling_fails_closed(tmp_path):
    script = shutil.copyfile(reader.__file__, tmp_path / "reader.py")
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(script), str(tmp_path)],
        input="",
        capture_output=True,
        encoding="utf8",
        check=False,
        timeout=10,
    )
    assert process.returncode and not process.stdout
    assert process.stderr.strip() == "Receipt reader unavailable."
