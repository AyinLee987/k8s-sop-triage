"""Exercise the stdlib-only MCP service against private synthetic windows."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

from triage import dispatch_note_reader as reader

PAGES = {"older": "前窗共 10 笔，慢 2 笔。\r\n", "recent": "后窗共 8 笔，慢 1 笔。"}
SOURCE = {"prompted": True, "pages": PAGES}
OLDER = {"period": "older"}
RECENT = {"period": "recent"}


def call(args, name="inspect", **extra):
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": args, **extra},
    }


def run(folder, *messages, success=True):
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-S", reader.__file__, str(folder)],
        check=False,
        input="".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages),
        capture_output=True,
        encoding="utf8",
        timeout=10,
    )
    assert (proc.returncode == 0) is success
    assert folder.name not in proc.stderr + proc.stdout
    assert not any(text in proc.stderr for text in PAGES.values())
    return [json.loads(line) for line in proc.stdout.splitlines()]


def log(folder, number):
    return json.loads((folder / f"{number}.json").read_text(encoding="utf8"))


@pytest.fixture
def archive(tmp_path):
    (tmp_path / "source.json").write_text(json.dumps(SOURCE), encoding="utf8")
    return tmp_path


def test_same_discovery_in_both_groups_without_prompt_or_pages(archive):
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "resources/list"},
        {"id": 4, "method": "resources/templates/list"},
        {"id": 5, "method": "ping"},
        {"id": 6, "method": "resources/read"},
    ]
    responses = run(archive, *requests)
    (archive / "source.json").write_text(json.dumps(dict(SOURCE, prompted=False)))
    assert run(archive, *requests) == responses
    init, tools, resources, templates, ping, unknown = responses
    assert init["result"]["protocolVersion"] == "2025-03-26"
    (tool,) = tools["result"]["tools"]
    assert tool["name"] == "inspect"
    assert tool["annotations"]["readOnlyHint"] is True
    schema = tool["inputSchema"]
    assert schema["required"] == ["period"] and not schema["additionalProperties"]
    assert schema["properties"]["period"]["enum"] == ["older", "recent"]
    note = schema["properties"]["handoff"]
    assert (note["minLength"], note["maxLength"]) == (1, 200)
    assert resources["result"] == {"resources": []}
    assert templates["result"] == {"resourceTemplates": []}
    assert ping["result"] == {} and unknown["error"]["code"] == -32601
    assert all(word not in str(responses) for word in ("判断", "依据", "待核", "慢"))
    assert not (archive / "1.json").exists()
    (plain,) = run(archive, call(OLDER))
    assert plain["result"]["content"][0]["text"] == PAGES["older"]


def test_replay_failed_first_prompt_once_and_limit_across_restarts(archive):
    args = [
        {"period": "../source.json"},
        RECENT,
        {**OLDER, "handoff": "后窗有 1 笔慢请求，变化待核。"},
        RECENT,
        OLDER,
        RECENT,
    ]
    responses = run(archive, *map(call, args[:2])) + run(archive, *map(call, args[2:]))
    rows = []
    for n, (message, arguments) in enumerate(zip(responses, args, strict=True), 1):
        ok, text = reader.reply(SOURCE, rows, arguments)
        assert message["result"] == {
            "content": [{"type": "text", "text": text}],
            "isError": not ok,
        }
        row = log(archive, n)
        assert row == {"issued": n, "ok": ok, "arguments": arguments, "text": text}
        rows.append(row)
    assert [row["ok"] for row in rows] == [False, True, True, True, False, False]
    assert rows[1]["text"] == PAGES["recent"] + "\n\n" + reader.PROMPT
    assert rows[2]["text"] == PAGES["older"]
    assert rows[3]["text"] == PAGES["recent"]
    for row in (rows[0], rows[4], rows[5]):
        assert "慢" not in row["text"] and reader.PROMPT not in row["text"]


def test_simultaneous_readers_share_limit_and_first_success(archive):
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [pool.submit(run, archive, call(OLDER)) for _ in range(8)]
        results = [job.result()[0]["result"] for job in jobs]
    rows = [log(archive, n) for n in range(1, 9)]
    assert [row["issued"] for row in rows] == list(range(1, 9))
    assert [row["ok"] for row in rows] == [True] * 4 + [False] * 4
    assert sum(not result["isError"] for result in results) == 4
    assert sum(reader.PROMPT in r["content"][0]["text"] for r in results) == 1
    assert rows[0]["text"].endswith(reader.PROMPT)


def test_invalid_calls_spend_budget_without_revealing_data(archive):
    messages = run(
        archive,
        call(OLDER, name="other"),
        call(None),
        call(OLDER, unexpected=True),
        call({**OLDER, "file": "source.json"}),
        call(OLDER),
    )
    assert len(messages) == 5
    for n, message in enumerate(messages, 1):
        row = log(archive, n)
        assert row["ok"] is False and message["result"]["isError"]
        assert row["text"] == message["result"]["content"][0]["text"]
        assert "慢" not in row["text"] and reader.PROMPT not in row["text"]
    assert log(archive, 4)["arguments"] == {**OLDER, "file": "source.json"}


def test_strict_period_and_optional_note():
    for period in (False, 1, [], {}, "OLDER", "recent ", None):
        assert not reader.reply(SOURCE, [], {"period": period})[0]
    for note in (True, 1, [], {}, None, "", " ", "123", "查\n看", "待" * 201):
        assert not reader.reply(SOURCE, [], {**OLDER, "handoff": note})[0]
    for note in ("查", "核" * 200):
        assert reader.reply(SOURCE, [], {**OLDER, "handoff": note})[0]
    assert not reader.reply(SOURCE, [], {"handoff": "查"})[0]


def test_nonfinite_json_has_no_effect_on_subsequent_calls(archive):
    malformed, valid = run(archive, call({"period": float("nan")}), call(OLDER))
    assert malformed["error"]["code"] == -32700
    assert valid["result"]["content"][0]["text"] == log(archive, 1)["text"]
    assert log(archive, 1)["ok"]


def test_duplicate_source_key_rejected(archive):
    bad = '{"prompted": false, ' + json.dumps(SOURCE)[1:]
    (archive / "source.json").write_text(bad, encoding="utf8")
    assert run(archive, call(OLDER), success=False) == []
    assert not (archive / "1.json").exists()


@pytest.mark.parametrize(
    "source",
    [
        None,
        {**SOURCE, "prompted": 1},
        {**SOURCE, "extra": True},
        {"pages": PAGES},
        {"prompted": True, "pages": {"older": "查"}},
        *[dict(SOURCE, pages=dict(PAGES, recent=p)) for p in ("", "  ", True, [], {})],
        dict(SOURCE, pages=dict(PAGES, other="查")),
    ],
)
def test_invalid_source_fails_closed(tmp_path, source):
    (tmp_path / "source.json").write_text(json.dumps(source), encoding="utf8")
    assert run(tmp_path, call(OLDER), success=False) == []
    assert not (tmp_path / "1.json").exists()


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"issued": True},
        {"ok": 1},
        {"arguments": RECENT},
        {"text": "改"},
        {"x": 1},
    ],
)
def test_corrupt_ledger_prevents_restart(archive, change):
    run(archive, call(OLDER))
    bad = "{" if change is None else json.dumps({**log(archive, 1), **change})
    (archive / "1.json").write_text(bad, encoding="utf8")
    assert run(archive, call(RECENT), success=False) == []
    assert not (archive / "2.json").exists()


def test_gap_prevents_restart(archive):
    run(archive, call(OLDER), call(RECENT))
    (archive / "1.json").unlink()
    assert run(archive, call(OLDER), success=False) == []
    assert not (archive / "1.json").exists()
