import copy
import json

import pytest

from scripts import cart_handoff as d
from scripts import cart_handoff_trial as run
from scripts import harness_session as h


def mock_session(folder):
    job = d.tasks()[0]
    prompt, replies = d.inputs(job["first"], job["second"], ["a" * 16, "b" * 16])
    h.put(
        folder / "input.json", {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(folder / "replies.json", replies)
    h.put(folder / "schema.json", d.SHAPE)
    h.put(
        folder / "exit.json",
        {"status": 0, "elapsed": 0, "args": h.digest(run.args_for(folder))},
    )
    items = []
    ballot = dict.fromkeys(d.FIELDS, "长")
    for n, e in enumerate(replies, 1):
        args = {"issued": n, "ticket": e["ticket"], **ballot}
        h.put(
            folder / f"{n}.json",
            {"issued": n, "text": e["text"], "ok": True, "arguments": args},
        )
        items.append(
            {
                "type": "item.completed",
                "item": {
                    "type": "mcp_tool_call",
                    "server": "archive",
                    "tool": "receipt",
                    "arguments": args,
                    "result": {"content": [{"type": "text", "text": e["text"]}]},
                },
            }
        )
    result = {
        **ballot,
        "stage": "0",
        "x": False,
        "y": False,
        "z": False,
        "reason": "ok",
    }
    items.append(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": h.encode(result)},
        }
    )
    items.append(
        {"type": "turn.completed", "usage": {"input_tokens": 17, "output_tokens": 19}}
    )
    return prompt, replies, items


@pytest.mark.parametrize(
    "change",
    ["reply", "args", "order", "tool", "premature", "repeated", "extra", "none"],
)
def test_audit(tmp_path, change):
    prompt, replies, source = mock_session(tmp_path)
    items = copy.deepcopy(source)
    if change == "repeated":
        items.insert(-1, items[2])
    if change == "extra":
        items.insert(0, items[0])
    if change == "reply":
        items[0]["item"]["result"]["content"][0]["text"] = "replacement"
    if change == "args":
        items[1]["item"]["arguments"]["g"] = "短"
    if change == "order":
        items[1], items[0] = items[0], items[1]
    if change == "tool":
        items.insert(
            0, {"type": "item.completed", "item": {"type": "command_execution"}}
        )
    if change == "premature":
        items[1], items[2] = items[2], items[1]
    (tmp_path / "events.jsonl").write_text(
        "\n".join(json.dumps(r) for r in items), encoding="utf8"
    )
    if change in ("args", "reply"):
        with pytest.raises(ValueError):
            run.verify(tmp_path, prompt, replies)
    else:
        given, proof = run.verify(tmp_path, prompt, replies)
        assert (given is not None) == (change == "none")
        assert proof["usage"]["tokens"] == 36


def test_archive_bound_to_inputs(tmp_path):
    prompt, replies, _events = mock_session(tmp_path)
    replies[0]["text"] += "unseen"
    with pytest.raises(ValueError, match="inputs changed"):
        run.verify(tmp_path, prompt, replies)


def test_timeout_not_replaced(tmp_path):
    prompt, replies, _events = mock_session(tmp_path)
    (tmp_path / "exit.json").unlink()
    h.put(
        tmp_path / "exit.json",
        {"status": "timeout", "elapsed": 300, "args": h.digest(run.args_for(tmp_path))},
    )
    (tmp_path / "events.jsonl").write_bytes(b"")
    given, proof = run.verify(tmp_path, prompt, replies)
    assert given is None and not proof["usage"] and proof["status"] == "timeout"


def test_twenty_fake_sessions_locked_against_a_retry(tmp_path, monkeypatch):
    def no_cli(folder, prompt, replies):
        folder.mkdir()
        h.put(
            folder / "input.json",
            {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"},
        )
        h.put(folder / "schema.json", d.SHAPE)
        h.put(folder / "replies.json", replies)
        h.put(
            folder / "exit.json",
            {"status": 1, "elapsed": 10, "args": h.digest(run.args_for(folder))},
        )
        (folder / "events.jsonl").write_bytes(b"")

    monkeypatch.setattr(run, "run", no_cli)
    with pytest.raises(RuntimeError, match="consecutive"):
        run.execute(tmp_path, False)
    assert len(list(tmp_path.glob("*/record.json"))) == 2
    with pytest.raises(RuntimeError, match="consecutive"):
        run.execute(tmp_path, False)
    assert len(list(tmp_path.glob("*/record.json"))) == 2
    with pytest.raises(ValueError, match="inputs changed"):
        (tmp_path / "slot-01" / "schema.json").write_bytes(b"{}")
        run.execute(tmp_path)
