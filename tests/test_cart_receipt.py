"""Exercise the standalone cart archive with synthetic credentials."""

import json
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import product

import pytest

from scripts.harness_session import decode
from triage import cart_receipt as reader
from triage import nested_receipt

FIRST = "1234567890abcdef"
SECOND = "fedcba0987654321"
REPLIES = [
    {"ticket": FIRST, "text": "前" * 13_000 + "\r\n本屏凭据 " + SECOND + "\n"},
    {"ticket": SECOND, "text": "第二次独立回执"},
]


def args(number):
    return {
        "issued": number,
        "ticket": REPLIES[number - 1]["ticket"],
        "g": "未定",
        "a": "长",
        "r": "短",
    }


def call(arguments, name="receipt"):
    return {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def run(folder, *messages, success=True):
    process = subprocess.run(
        [sys.executable, "-I", "-B", "-S", reader.__file__, str(folder)],
        check=False,
        input="".join(json.dumps(m) + "\n" for m in messages),
        capture_output=True,
        encoding="utf8",
        timeout=10,
    )
    assert (process.returncode == 0) is success
    assert folder.name not in process.stdout + process.stderr
    assert FIRST not in process.stderr and SECOND not in process.stderr
    return [json.loads(line) for line in process.stdout.splitlines()]


def log(folder, number):
    return json.loads((folder / f"{number}.json").read_text(encoding="utf8"))


@pytest.fixture
def archive(tmp_path):
    (tmp_path / "replies.json").write_text(json.dumps(REPLIES), encoding="utf8")
    return tmp_path


def test_protocol_no_ticket_or_text_in_discovery(archive):
    messages = run(
        archive,
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "resources/list"},
        {"id": 4, "method": "resources/templates/list"},
        {"id": 5, "method": "ping"},
        {"id": 6, "method": "resources/read"},
    )
    init, tools, resources, templates, ping, unknown = messages
    assert init["result"]["protocolVersion"] == "2025-03-26"
    (tool,) = tools["result"]["tools"]
    assert tool["name"] == "receipt"
    schema = tool["inputSchema"]
    assert set(schema["required"]) == set(schema["properties"]) == set(args(1))
    assert schema["additionalProperties"] is False
    assert resources["result"] == {"resources": []}
    assert templates["result"] == {"resourceTemplates": []}
    assert ping["result"] == {}
    assert unknown["error"]["code"] == -32601
    for row in REPLIES:
        assert row["ticket"] not in str(messages)
        assert row["text"] not in str(messages)
    assert not (archive / "1.json").exists()


def test_full_reply_and_ledger_across_restarts_match_harness(archive):
    events = []
    for n in (1, 2):
        (response,) = run(archive, call(args(n)))
        text = REPLIES[n - 1]["text"]
        assert response["result"] == {
            "isError": False,
            "content": [{"type": "text", "text": text}],
        }
        assert log(archive, n) == {
            "issued": n,
            "ok": True,
            "text": text,
            "arguments": args(n),
        }
        events.append(
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "archive",
                    "tool": "receipt",
                    "arguments": args(n),
                    "result": response["result"],
                },
            }
        )
    events.extend(
        [
            {"type": "item.completed", "item": {"type": "agent_message", "text": "{}"}},
            {"type": "turn.completed", "usage": {}},
        ]
    )
    raw = "\n".join(map(json.dumps, events)).encode()
    assert decode(raw, archive, True)["reads"] == [log(archive, 1), log(archive, 2)]
    (denied,) = run(archive, call(args(2)))
    assert denied["result"]["isError"] and log(archive, 3)["ok"] is False
    with pytest.raises(ValueError, match="audit"):
        decode(raw, archive, True)


@pytest.mark.parametrize(
    "change",
    [
        {"issued": True},
        {"issued": 1.0},
        {"issued": "1"},
        {"issued": 2},
        {"ticket": SECOND},
        {"ticket": FIRST.upper()},
        {"ticket": FIRST + "\n"},
        {"g": ["长"]},
        {"a": "不明"},
        {"r": None},
        {"extra": 0},
    ],
)
def test_strict_arguments(change):
    assert not reader.validate({**args(1), **change}, FIRST, 1)


def test_pure_validator_checks_reference_credential_and_screen_too():
    assert reader.validate(args(1), FIRST, 1)
    assert reader.validate(args(2), SECOND, 2)
    assert not reader.validate(args(1), FIRST, True)
    assert not reader.validate({**args(1), "issued": 3}, FIRST, 3)
    for ticket in ("", FIRST.upper(), FIRST[:-1], FIRST + "0", None):
        assert not reader.validate({**args(1), "ticket": ticket}, ticket, 1)
    for key in args(1):
        partial = args(1)
        del partial[key]
        assert not reader.validate(partial, FIRST, 1)


@pytest.mark.parametrize(
    "bad",
    [
        call(args(2)),
        call({**args(1), "ticket": SECOND}),
        call(args(1), name="other"),
        call(None),
        call({}),
        call({**args(1), "g": "未定 "}),
    ],
)
def test_error_spends_first_slot_and_locks_followups(archive, bad):
    messages = run(archive, bad, call(args(2)), call(args(1)))
    assert len(messages) == 3
    for n, message in enumerate(messages, 1):
        assert message["result"]["isError"]
        assert log(archive, n)["issued"] == n
        assert log(archive, n)["ok"] is False
        assert log(archive, n)["text"] == message["result"]["content"][0]["text"]
    assert log(archive, 1)["arguments"] == (bad["params"]["arguments"] or {})
    for row in REPLIES:
        assert row["text"] not in str(messages)
        assert row["ticket"] not in str(messages)


def test_duplicate_first_or_wrong_ticket_cannot_reopen_second_slot(archive):
    run(archive, call(args(1)))
    second, third = run(archive, call({**args(2), "ticket": FIRST}), call(args(2)))
    assert second["result"]["isError"] and third["result"]["isError"]
    assert REPLIES[1]["text"] not in str((second, third))
    assert log(archive, 1)["ok"] is True


@pytest.mark.parametrize("partial", ["", '{"issued":1,', '{"issued":1,"ok":true}'])
def test_second_attempt_requires_complete_first_receipt(archive, partial):
    (archive / "1.json").write_text(partial, encoding="utf8")
    (denied,) = run(archive, call(args(2)))
    assert denied["result"]["isError"] and log(archive, 2)["ok"] is False
    assert (archive / "1.json").read_text(encoding="utf8") == partial


def test_simultaneous_readers_cannot_both_claim_second_slot(archive):
    run(archive, call(args(1)))
    with ThreadPoolExecutor(max_workers=2) as pool:
        batch = [pool.submit(run, archive, call(args(2))) for _ in range(2)]
        outcomes = [job.result()[0]["result"] for job in batch]
    assert sum(not item["isError"] for item in outcomes) == 1
    assert [log(archive, i)["ok"] for i in (1, 2, 3)] == [True, True, False]


@pytest.mark.parametrize(
    "replies",
    [
        None,
        [],
        [REPLIES[1]],
        [REPLIES[1]] * 2,
        [{"ticket": "invalid", "text": "private"}, REPLIES[1]],
        [{"ticket": FIRST, "text": ""}, REPLIES[1]],
        [{"ticket": FIRST, "text": 1}, REPLIES[1]],
        [{"ticket": FIRST, "text": "private", "other": 1}, REPLIES[1]],
    ],
)
def test_invalid_archive_exposes_nothing(tmp_path, replies):
    (tmp_path / "replies.json").write_text(json.dumps(replies), encoding="utf8")
    assert run(tmp_path, call(args(1)), success=False) == []
    assert not (tmp_path / "1.json").exists()


def test_only_field_names_and_description_change_in_tool_contract():
    expected = json.loads(json.dumps(nested_receipt.TOOL))
    schema = expected["inputSchema"]
    assert reader.FIELDS == ("g", "a", "r")
    assert reader.OPTIONS == ("长", "短", "未定")
    for old, new in zip(nested_receipt.FIELDS, reader.FIELDS, strict=True):
        schema["properties"][new] = schema["properties"].pop(old)
        schema["required"][schema["required"].index(old)] = new
    expected["description"] = reader.TOOL["description"]
    assert reader.TOOL == expected
    assert reader.TICKET == nested_receipt.TICKET
    assert reader.DENIED == nested_receipt.DENIED
    assert not reader.validate(
        {"issued": 1, "ticket": FIRST, "catalog": "短", "local": "短", "outside": "短"},
        FIRST,
        1,
    )


def test_all_choices_are_accepted_on_both_screens():
    for number, g, a, r in product((1, 2), *([reader.OPTIONS] * 3)):
        data = dict(args(number), g=g, a=a, r=r)
        assert reader.validate(data, data["ticket"], number)


def test_replay_of_identical_call_spends_second_slot(archive):
    first = call(args(1))
    ok, replay, final = run(archive, first, first, call(args(2)))
    assert not ok["result"]["isError"]
    assert log(archive, 1)["arguments"] == log(archive, 2)["arguments"]
    for response in (replay, final):
        assert response["result"] == {
            "isError": True,
            "content": [{"type": "text", "text": reader.DENIED}],
        }


def test_standalone_copy_with_bad_json_and_notification(archive):
    script = shutil.copyfile(reader.__file__, archive / "reader.py")
    first = call(args(1))
    notification = {k: v for k, v in first.items() if k != "id"}
    payload = "{\n" + "".join(
        json.dumps(msg, ensure_ascii=False) + "\n"
        for msg in (notification, first, call(args(2)))
    )
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-S", str(script), str(archive)],
        input=payload,
        cwd=archive,
        capture_output=True,
        encoding="utf8",
        check=True,
        timeout=10,
    )
    error, *receipts = map(json.loads, result.stdout.splitlines())
    assert not result.stderr
    assert error["id"] is None and error["error"]["code"] == -32700
    assert len(receipts) == 2
    for i, reply in enumerate(receipts, 1):
        assert not reply["result"]["isError"]
        assert log(archive, i)["arguments"] == args(i)


@pytest.mark.parametrize(
    "change",
    [
        {"issued": True},
        {"ok": 1},
        {"text": "unrelated"},
        {"arguments": {**args(1), "ticket": SECOND}},
        {"extra": True},
    ],
)
def test_changed_first_receipt_denies_second(archive, change):
    run(archive, call(args(1)))
    altered = {**log(archive, 1), **change}
    (archive / "1.json").write_text(json.dumps(altered), encoding="utf8")
    (reply,) = run(archive, call(args(2)))
    assert reply["result"]["isError"]
    assert log(archive, 1) == altered
    assert log(archive, 2)["text"] == reader.DENIED
