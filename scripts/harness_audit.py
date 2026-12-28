"""Reconcile a finished local trial with raw CLI events, stored lookups and original inputs."""

import sys
from pathlib import Path
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import harness_session as session
from scripts import harness_transfer as flow
from triage.harness_reader import clip


def verify_session(folder, prompt, shape, replies=None):
    reader = replies is not None
    model = session.EXECUTOR if reader else session.EDITOR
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
    raw = session.decode((folder / "events.jsonl").read_bytes(), folder, reader)
    if any(data[k] != v for k, v in raw.items()):
        raise ValueError("session disagrees with CLI or tool records")
    if reader:
        if session.get(folder / "replies.json") != replies:
            raise ValueError("changed evidence")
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


if __name__ == "__main__":
    print(session.encode(audit_run(Path(sys.argv[1]).resolve())))
