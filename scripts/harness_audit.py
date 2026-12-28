"""Reconcile a finished local trial with raw CLI events, stored lookups and original inputs."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import harness_session as session
from scripts import harness_transfer as flow
from triage.harness_reader import clip


def verify_session(
    folder, prompt, shape, replies=None, *, fixed_read=False, library=False
):
    reader = replies is not None
    model = (
        session.EXECUTOR if (reader and not library) or fixed_read else session.EDITOR
    )
    if library != (folder / "library.json").is_file():
        raise ValueError("reader mode changed")
    expected = session.digest([model, prompt, shape, replies])
    data = session.get(folder / "session.json")
    request = session.get(folder / "input.json")
    if (
        data["model"] != model
        or data["effort"] != "high"
        or request != {"prompt": prompt, "model": model, "input_hash": expected}
        or data["input_hash"] != expected
        or session.get(folder / "schema.json") != shape
    ):
        raise ValueError("request does not match frozen inputs")
    events = (folder / "events.jsonl").read_bytes()
    raw = session.decode(events, folder, reader, library=library)
    if any(data[k] != v for k, v in raw.items()):
        raise ValueError("session disagrees with CLI or tool records")
    if reader:
        if session.get(folder / "replies.json") != replies:
            raise ValueError("changed evidence")
        delivered = []
        for line in events.splitlines():
            event = json.loads(line)
            item = event.get("item", {})
            if (
                event["type"] == "item.completed"
                and item.get("type") == "mcp_tool_call"
            ):
                delivered.append(
                    (item["arguments"]["issued"], item["result"]["content"])
                )
        expected_messages = [
            (e["issued"], [{"type": "text", "text": e["text"]}]) for e in raw["reads"]
        ]
        if sorted(delivered, key=lambda x: x[0]) != sorted(
            expected_messages, key=lambda x: x[0]
        ):
            raise ValueError("CLI tool output differs from the receipt ledger")
        for entry in raw["reads"]:
            n = entry["issued"]
            if (
                type(n) is not int
                or not 1 <= n <= len(replies)
                or entry["text"] != clip(replies[n - 1])
            ):
                raise ValueError("invalid delivered evidence")
    return data


def audit_run(root):
    # Force a read-only replay. Even a missing directory may never cause a fresh model call.
    for name in ("frozen", "order", "actions", "score"):
        if not (root / (name + ".json")).is_file():
            raise ValueError("need completed trial")
    with (
        patch("scripts.harness_probe.call", side_effect=verify_session) as actors,
        patch("scripts.harness_transfer.call", side_effect=verify_session) as editors,
        patch.object(
            flow, "put", side_effect=RuntimeError("cannot create files during audit")
        ),
    ):
        flow.train(root)
        rows = flow.verify(root)
        summary = flow.summarize(root)
        if actors.call_count != 20 or editors.call_count != 4 or len(rows) != 12:
            raise ValueError("incomplete trial")
    return {
        "executor": actors.call_count,
        "editor": editors.call_count,
        "score_hash": session.digest(summary),
        "schedule_hash": session.digest(session.get(root / "order.json")),
    }


def audit_fixed(root):
    from scripts import harness_fixed as fixed

    audit_run(root)
    stage = root / "fixed"
    for name in (
        "schedule",
        "block1",
        "block2",
        "actions",
        "support",
        "score",
        *(c + "_map" for c in fixed.DESIGN),
    ):
        if not (stage / (name + ".json")).is_file():
            raise ValueError("need completed fixed trial")
    fail = RuntimeError("cannot create files during audit")
    with (
        patch.object(fixed, "call", side_effect=verify_session) as calls,
        patch.object(fixed, "put", side_effect=fail),
        patch.object(flow, "put", side_effect=fail),
    ):
        fixed.execute(root)
        fixed.judge(root)
        report = fixed.summarize_fixed(root)
        if calls.call_count != 26:
            raise ValueError("incomplete fixed trial")
    return {"sessions": calls.call_count, "score_hash": session.digest(report)}


if __name__ == "__main__":
    audit = audit_fixed if "--fixed" in sys.argv[2:] else audit_run
    print(session.encode(audit(Path(sys.argv[1]).resolve())))
