"""The isolated reader must return the selected text exactly once, even across restarts."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from triage import dispatch_note_reader as original
from triage import row_delivery_reader as reader

FULL = {"command": "logs frontend"}
FILTERED = {**FULL, "include": "selected=yes"}


@pytest.fixture
def source():
    routes = ["checkout", "product", "home", "cart", "other"]
    return {
        "lines": [
            f"n={n:04} mark={n:016x} route={routes[n % 5]} status={100 + n % 500} "
            f"elapsed_ms={n % 2 * 60000} selected={'yes' if n in (1, 768, 1536) else 'no'}"
            for n in range(1, 1537)
        ]
    }


@pytest.fixture
def folder(tmp_path, source):
    (tmp_path / "source.json").write_text(json.dumps(source), encoding="utf8")
    return tmp_path


def call(args, name="inspect"):
    return {
        "id": 42,
        "method": "tools/call",
        "params": {"name": name, "arguments": args},
    }


def run(path, *requests, ok=True):
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-S", reader.__file__, str(path)],
        input="".join(json.dumps(req) + "\n" for req in requests),
        encoding="utf8",
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert (proc.returncode == 0) is ok
    assert str(path) not in proc.stderr + proc.stdout
    return [json.loads(line)["result"] for line in proc.stdout.splitlines()]


def test_stdio_isolation_and_replay(folder, source):
    discovery, page = run(folder, {"id": 1, "method": "tools/list"}, call(FULL))
    assert discovery == {"tools": [reader.TOOL]}
    assert original.TOOL["inputSchema"]["required"] == ["period"]
    text = "\n".join(source["lines"])
    assert page == {"content": [{"type": "text", "text": text}], "isError": False}
    assert reader._history(folder, source) == [
        {"issued": 1, "arguments": FULL, "text": text, "ok": True}
    ]
    (blocked,) = run(folder, call(FILTERED))
    assert blocked["isError"] and "mark=" not in blocked["content"][0]["text"]
    assert [r["ok"] for r in reader._history(folder, source)] == [True, False]


def test_fixed_window_uses_raw_line_order(folder, source):
    args = {**FULL, "skip": 704, "take": 128}
    (reply,) = run(folder, call(args))
    assert reply["content"][0]["text"].splitlines() == source["lines"][704:832]
    assert reader._history(folder, source)[0]["arguments"] == args


def test_filter_before_paging_and_empty_result(source):
    lines = source["lines"]
    assert reader.reply(source, [], FILTERED) == (
        True,
        "\n".join([lines[0], lines[767], lines[-1]]),
    )
    assert reader.reply(source, [], {**FILTERED, "skip": 1, "take": 1}) == (
        True,
        lines[767],
    )
    for options in ({"skip": 1536}, {"include": "s.*yes"}, {"include": "SELECTED=YES"}):
        assert reader.reply(source, [], {**FULL, **options}) == (True, "(no rows)")


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"command": "logs frontend "},
        {**FULL, "take": 0},
        {**FULL, "take": 1.0},
        {**FULL, "take": True},
        {**FULL, "skip": -1},
        {**FULL, "skip": False},
        {**FULL, "include": None},
        {**FULL, "path": "source.json"},
    ],
)
def test_invalid_arguments_consume_only_read(folder, source, args):
    first, second = run(folder, call(args), call(FULL))
    assert first["isError"] and second["isError"]
    assert [r["ok"] for r in reader._history(folder, source)] == [False, False]


def test_unknown_method_and_damaged_ledger(folder, source):
    first, second = run(folder, call(FULL, "other"), call(FULL))
    assert first["isError"] and second["isError"]
    row = reader._history(folder, source)[0]
    (folder / "1.json").write_text(json.dumps({**row, "ok": True}), encoding="utf8")
    assert run(folder, call(FULL), ok=False) == []
    assert not (folder / "3.json").exists()


def test_concurrent_sessions_have_one_winner(folder, source):
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: run(folder, call(FILTERED))[0], range(4)))
    assert sum(not r["isError"] for r in results) == 1
    assert [r["ok"] for r in reader._history(folder, source)] == [
        True,
        False,
        False,
        False,
    ]


@pytest.mark.parametrize(
    "old,new",
    [
        ("n=0001", "n=0002"),
        ("0000000000000001", "0000000000000002"),
        ("0000000000000001", "000000000000000A"),
        ("route=product", "route=private"),
        ("status=101", "status=600"),
        ("elapsed_ms=60000", "elapsed_ms=60001"),
        ("selected=yes", "selected=no"),
        ("yes", "yes\n"),
        ("yes", "yes ignored"),
    ],
)
def test_reject_invalid_rows(source, old, new):
    lines = source["lines"]
    assert old in lines[0]
    lines[0] = lines[0].replace(old, new)
    with pytest.raises(ValueError):
        reader.reply(source, [], FULL)


def test_wrong_shape_and_row_count(source):
    for bad in ([], None, {**source, "extra": 0}, {"lines": source["lines"][:-1]}):
        with pytest.raises(ValueError):
            reader.reply(bad, [], FULL)
