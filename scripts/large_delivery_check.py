"""Compare one public inspect completion with its source, entirely in memory."""

import json
import re
from os.path import commonprefix

from scripts.incident_events import _response, _unique


def _visible_texts(value):
    """Accept public exec strings or their text blocks. Never descend into tool inputs."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for block in value:
            yield from _visible_texts(block)
    elif isinstance(value, dict) and value.get("type") in (None, "text", "output_text"):
        for key in ("text", "content", "output", "result"):
            if key in value:
                yield from _visible_texts(value[key])


def _flags(marks, texts):
    return "".join("1" if any(m in s for s in texts) else "0" for m in marks)


def _completion(raw, marks):
    active = set()
    target = text = None
    exec_marks = "???"
    for line in raw.splitlines():
        if not line.strip():
            continue
        event = json.loads(line, object_pairs_hook=_unique)
        kind = event["type"]
        if kind not in ("item.started", "item.completed"):
            continue
        item = event["item"]
        if item["type"] == "tool_call":
            if item.get("tool") not in ("exec", "functions.exec") or item.get(
                "namespace"
            ) not in (None, "functions"):
                continue
            uid = item.get("id")
            if not isinstance(uid, str) or not uid:
                continue
            if kind == "item.started":
                active.add(uid)
            else:
                if uid == target and uid in active:
                    texts = list(
                        _visible_texts([item.get("output"), item.get("result")])
                    )
                    if texts:
                        exec_marks = _flags(marks, texts)
                active.discard(uid)
            continue
        if kind != "item.completed" or item["type"] != "mcp_tool_call":
            continue
        if (
            text is not None
            or item.get("server") != "oncall"
            or item.get("tool") != "inspect"
            or not _response(item)[0]
        ):
            raise ValueError("expected one successful oncall.inspect result")
        text = item["result"]["content"][0]["text"]
        # Check the entire wire event, not only the text block. Also cover escaped
        # ASCII in the decoded text, which could otherwise be mistaken for missing.
        mcp_marks = _flags(marks, (line.decode("utf8"), text))
        if len(active) == 1:
            target = next(iter(active))
    if text is None:
        raise ValueError("missing inspect completion")
    return text, mcp_marks, exec_marks


def measure(raw: bytes, body: str, marks: list[str]) -> dict[str, int | str]:
    """Return nonoverlapping UTF-8 edge lengths and mark flags in the supplied order."""
    if (
        not isinstance(raw, bytes)
        or not isinstance(body, str)
        or not isinstance(marks, list)
        or len(marks) != 3
        or not all(
            isinstance(m, str) and re.fullmatch("[0-9a-fA-F]{24}", m) for m in marks
        )
        or len(set(marks)) != 3
    ):
        raise ValueError("invalid measurement inputs")
    try:
        received, mcp_marks, exec_marks = _completion(raw, marks)
        a, b = body.encode("utf8"), received.encode("utf8")
    except (TypeError, ValueError, KeyError, RecursionError):
        # No parser exception (which could contain the log line) may be exposed.
        raise ValueError("invalid inspect stream") from None
    prefix = len(commonprefix([a, b]))
    suffix = len(commonprefix([a[prefix:][::-1], b[prefix:][::-1]]))
    return {
        "prefix_bytes": prefix,
        "suffix_bytes": suffix,
        "same": int(a == b),
        "received_bytes": len(b),
        "mcp_marks": mcp_marks,
        "exec_marks": exec_marks,
    }
