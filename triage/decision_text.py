"""A private, single-span text preview in the original answer's formatting.

Return visible content only, never an executable message. The caller must
review other wording and decide what to do with the candidate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from triage import (
    cart_claim,
    decision_context,
    dispatch_review,
    holmes_io,
    trajectory,
)

_SPACE = re.compile(r"[ \r\n\t]*").match


@dataclass(frozen=True, slots=True)
class TextPreview:
    summary: dict
    content: str = field(repr=False)


def _require(value):
    if not value:
        raise ValueError("inconsistent wording span")


def _token(content, original, index, field_name="explains"):
    """Find one string token by decoded keys, never by matching the old prose."""
    text = content.strip()
    fence = holmes_io.json_fence(text)
    raw = text[fence.body_start : fence.body_end] if fence else text
    _require(holmes_io._same_json(holmes_io.parse_object(raw.strip()), original))
    # The original was checked in full for duplicate keys, malformed JSON,
    # ambiguous output and extra fences before this positional walk.
    offset = len(content) - len(content.lstrip()) + (fence.body_start if fence else 0)
    decode = json.JSONDecoder().raw_decode
    pos = len(raw) - len(raw.lstrip())
    node = original
    _require(field_name in ("explains", "cause"))
    for wanted in ("root_causes", index, field_name):
        is_object = type(node) is dict
        _require(raw[pos] == ("{" if is_object else "["))
        pos = _SPACE(raw, pos + 1).end()
        for i in range(len(node)):
            key = i
            if is_object:
                key, end = decode(raw, pos)
                colon = _SPACE(raw, end).end()
                _require(raw[colon] == ":")
                pos = _SPACE(raw, colon + 1).end()
            if key == wanted:
                break
            _, end = decode(raw, pos)
            comma = _SPACE(raw, end).end()
            _require(raw[comma] == ",")
            pos = _SPACE(raw, comma + 1).end()
        else:
            raise ValueError("missing wording field")
        node = node[wanted]
    value, end = decode(raw, pos)
    _require(type(value) is str and value == node and raw[pos] == '"')
    return offset + pos, offset + end


def _bounds(token, value):
    """Map each decoded character boundary back into an already validated JSON string."""
    _require(json.loads(token) == value and type(value) is str)
    at = 1
    offsets = [at]
    for char in value:
        if token[at] != "\\":
            at += 1
        elif token[at + 1] != "u":
            at += 2
        else:
            at += 12 if ord(char) > 0xFFFF else 6
        offsets.append(at)
    _require(at == len(token) - 1)
    return offsets


def _change(content, original, revised, index, *, field_name="explains"):
    old = original["root_causes"][index][field_name]
    new = revised["root_causes"][index][field_name]
    _require(type(old) is type(new) is str and old != new)
    start, end = _token(content, original, index, field_name)
    bounds = _bounds(content[start:end], old)
    left = 0
    while left < min(len(old), len(new)) and old[left] == new[left]:
        left += 1
    a, b = len(old), len(new)
    while min(a, b) > left and old[a - 1] == new[b - 1]:
        a -= 1
        b -= 1
    i, j = start + bounds[left], start + bounds[a]
    inserted = json.dumps(new[left:b], ensure_ascii=False)[1:-1]
    candidate = content[:i] + inserted + content[j:]
    _require(
        candidate != content and holmes_io._same_json(trajectory.parse_report({"result": candidate}), revised)
    )
    return candidate, {
        "start_byte": len(content[:i].encode()),
        "removed_bytes": len(content[i:j].encode()),
        "inserted_bytes": len(inserted.encode()),
    }


def preview(history, pending, *, prompt):
    """Run all evidence checks afresh. Nothing saved or supplied as an edit authorizes a change."""
    try:
        pending, proposal = decision_context._prepare(history, pending, prompt)
        if not proposal:
            return None
        original = cart_claim._report(pending)
        field_name = proposal.summary["field"]
        index = int(field_name.split(".")[1])
        _require(field_name == f"root_causes.{index}.explains" and index >= 0)
        candidate, span = _change(pending["content"], original, proposal.report, index)
        _require(
            holmes_io._same_json(
                cart_claim._report({"role": "assistant", "content": candidate}), proposal.report
            )
        )
        context = decision_context._context(pending, proposal)
        return TextPreview({"version": 1, "state": "review_only", "span": span, "context": context}, candidate)
    except dispatch_review._INVALID:
        return None
