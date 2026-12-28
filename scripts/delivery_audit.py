"""Local, ephemeral comparison of text-only MCP results. Never store secrets, arguments or content."""

from __future__ import annotations

import hmac
import json
import secrets
from collections import Counter
from dataclasses import dataclass

INSPECT = ("oncall", "inspect")
RECEIPT = ("archive", "receipt")


@dataclass(frozen=True)
class Mark:
    scope: str
    state: str
    operation: str = ""
    arguments: str = ""
    payload: str = ""


def _tag(key, kind, data):
    if type(key) is not bytes or len(key) != 32:
        raise ValueError("expected an ephemeral 32-byte key")
    body = json.dumps(
        [kind, data],
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
        allow_nan=False,
    ).encode("utf8")
    return hmac.digest(key, body, "sha256").hex()


def _operation(tool, args):
    if isinstance(args, dict):
        if (
            tool == RECEIPT
            and set(args) == {"issued"}
            and type(args["issued"]) is int
            and args["issued"] > 0
        ):
            return args["issued"]
        if (
            tool == INSPECT
            and set(args) <= {"command", "include", "skip", "take"}
            and isinstance(args.get("command"), str)
            and args["command"].strip()
            and isinstance(args.get("include", ""), str)
            and all(type(args.get(k, 0)) is int for k in ("skip", "take"))
        ):
            return args["command"].split()
    return None


def project(key, tool, args, result, *, failed=False):
    """At the bridge use its final CallToolResult, including any empty-page placeholder."""
    scope = _tag(key, "scope", 1)
    unknown = Mark(scope, "unsupported")
    if failed:
        return Mark(scope, "error")
    if not isinstance(result, dict):
        return unknown
    if result.get("isError") is True or result.get("is_error") is True:
        return Mark(scope, "error")
    operation = _operation(tool, args)
    if (
        operation is None
        or set(result)
        - {"content", "structured_content", "structuredContent", "isError", "is_error"}
        or any(
            result.get(k) is not None
            for k in ("structured_content", "structuredContent")
        )
        or any(result.get(k, False) is not False for k in ("isError", "is_error"))
    ):
        return unknown
    blocks = result.get("content")
    if (
        not isinstance(blocks, list)
        or not blocks
        or not all(
            isinstance(b, dict)
            and set(b) == {"type", "text"}
            and b["type"] == "text"
            and isinstance(b["text"], str)
            for b in blocks
        )
    ):
        return unknown
    try:
        return Mark(
            scope,
            "ok",
            _tag(key, "operation", [tool, operation]),
            _tag(key, "arguments", [tool, args]),
            _tag(key, "blocks", [b["text"] for b in blocks]),
        )
    except (TypeError, ValueError, OverflowError):
        return unknown


def completed(key, event):
    """Consume only item.completed MCP events. Callers must scope the stream to one investigation."""
    if not isinstance(event, dict) or event.get("type") != "item.completed":
        raise ValueError("expected completed event")
    item = event.get("item")
    if not isinstance(item, dict) or item.get("type") != "mcp_tool_call":
        raise ValueError("expected MCP item")
    if item.get("status") not in ("completed", "failed") or "error" not in item:
        return Mark(_tag(key, "scope", 1), "unsupported")
    return project(
        key,
        (item.get("server"), item.get("tool")),
        item.get("arguments"),
        item.get("result"),
        failed=item["error"] is not None or item["status"] == "failed",
    )


def compare(left, right):
    """Compare joint multiplicities, never infer request identity from two local orderings."""
    left, right = list(left), list(right)
    states = Counter(m.state for m in left + right)
    common_key = len({m.scope for m in left + right}) == 1
    usable = bool(left and right and common_key and set(states) == {"ok"})
    same = usable and Counter(left) == Counter(right)
    return {
        "left": len(left),
        "right": len(right),
        "invalid": len(left) + len(right) - states["ok"],
        "match": same,
        "same_order": same and left == right,
        "repeated": same and len(set(left)) != len(left),
        **{
            attr: usable
            and Counter(getattr(x, attr) for x in left)
            == Counter(getattr(x, attr) for x in right)
            for attr in ("operation", "arguments", "payload")
        },
    }


def replay(root):
    from scripts import p0_step_trial
    from scripts.harness_session import get
    from triage.harness_reader import clip

    # Independent pre-existing plaintext verification includes the sealed prompts and call schedule.
    p0_step_trial.execute(root, audit=True)
    counts = Counter()
    for case in p0_step_trial.CASES:
        key = secrets.token_bytes(32)
        for arm in "ABCD":
            folder = root / "review" / case / arm
            replies = get(folder / "replies.json")
            sent = []
            for path in sorted(folder.glob("[0-9]*.json"), key=lambda p: int(p.stem)):
                row = get(path)
                idx = row["issued"]
                source = replies[idx - 1]
                if not row["ok"] or row["text"] != clip(source):
                    raise ValueError("unverified server page")
                text = row["text"]
                counts["clipped"] += int(text != source)
                counts["source_bytes"] += len(source.encode())
                counts["sent_bytes"] += len(text.encode())
                sent.append(
                    project(
                        key,
                        RECEIPT,
                        {"issued": idx},
                        {"content": [{"type": "text", "text": text}]},
                    )
                )
            seen = []
            with (folder / "events.jsonl").open("rb") as f:
                for line in f:
                    event = json.loads(line)
                    if (
                        event.get("type") == "item.completed"
                        and event.get("item", {}).get("type") == "mcp_tool_call"
                    ):
                        seen.append(completed(key, event))
            result = compare(sent, seen)
            counts["sessions"] += 1
            counts["pages"] += len(sent)
            counts["matches"] += int(result["match"])
            counts["reordered"] += int(result["match"] and not result["same_order"])
            counts["duplicate"] += int(result["repeated"])
    return dict(counts)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(json.dumps(replay(parser.parse_args().root)))
