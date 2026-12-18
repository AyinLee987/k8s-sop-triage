"""Locate related wording outside a proposed secondary latency edit.

This is a list of places for a human to compare, never a contradiction
classifier. Match only visible text. Exclude all provider metadata.
"""

from __future__ import annotations

import re
from copy import deepcopy
from unicodedata import normalize

from triage import (
    claim_resources,
    decision_qualification,
    dispatch_review,
    holmes_io,
    trajectory,
)

_PATTERNS = {
    "zero": re.compile(r"贡献(?:量)?(?:为|是|[:=])?(?:零(?![点零一二三四五六七八九十])|0(?:\.0+)?(?![\d.eE]))"),
    "no_effect": re.compile(
        r"(?:毫无|没有|无)(?:任何|直接)?(?:贡献|影响)"
        r"|[与和跟](?:(?:本次|此次|当前)的?)?(?:(?:下单|整体|请求|结账|端到端)的?)?"
        r"(?:延迟|时延|耗时|响应时间|慢请求)(?:完全|毫)?无关(?!键)"
    ),
    "outside": re.compile("窗口之?外"),
}
_FIELDS = {"cause", "explains", "evidence", "alternatives", "why", "object", "explanation", "unexplained"}


def _markers(text):
    # Match *mentions*, including questions or quoted denials. Never infer
    # that the author endorsed a phrase or referred to the selected failure.
    compact = "".join(normalize("NFKC", text).split())
    return [name for name, pattern in _PATTERNS.items() if pattern.search(compact)]


def _preamble(content):
    text = content.strip()
    fence = holmes_io.json_fence(text)
    if not fence:
        return ""
    if fence.blocks != 1 or text[fence.end :].strip():
        raise ValueError("ambiguous report")
    opening = text.rindex(chr(96) * 3, 0, fence.body_start)
    # Include leading blank lines when giving positions in the source.
    return content[: len(content) - len(content.lstrip()) + opening]


def _relation(target, item):
    """A service-name overlap does not identify a Kubernetes resource or role."""
    (name,) = trajectory.object_services(target)
    obj = item["object"]
    names = trajectory.object_services(obj)
    if not names:
        return "unnamed"
    if name not in names:
        return "other_service"
    if len(names) != 1:
        return "group"
    # No pod inventory is assumed for a pending answer.
    _, left = claim_resources._head(target, name, set())
    _, right = claim_resources._head(obj, name, set())
    return claim_resources._relation(left, right)


def _scan(values):
    """Walk decoded strings, without constructing private paths from arbitrary keys."""
    if isinstance(values, str):
        yield from _markers(values)
    elif isinstance(values, list):
        for value in values:
            yield from _scan(value)
    elif isinstance(values, dict):
        for value in values.values():
            yield from _scan(value)


def _fields(item, skip=None):
    hits = {}
    for key, value in item.items():
        if key == skip:
            continue
        kinds = set(_scan(value))
        if kinds:
            hits.setdefault(key if key in _FIELDS else "other", set()).update(kinds)
    return {key: sorted(kinds) for key, kinds in sorted(hits.items())}


def _context(pending, proposal):
    report = proposal.report
    field = proposal.summary["field"]
    index = int(field.split(".")[1])
    target = report["root_causes"][index]["object"]
    preamble = _preamble(pending["content"])
    lines = [
        {"line": i, "markers": markers}
        for i, line in enumerate(preamble.splitlines(), 1)
        if (markers := _markers(line))
    ]
    items = []
    for section in ("root_causes", "not_causes"):
        for i, item in enumerate(report.get(section, [])):
            selected = section == "root_causes" and i == index
            relation = "selected" if selected else _relation(target, item)
            fields = _fields(item, skip="explains" if selected else None)
            # Also retain a target-name overlap without explicit wording.
            if fields or relation not in ("selected", "other_service", "unnamed"):
                items.append({"item": f"{section}.{i}", "reference": relation, "markers": fields})
    top = _fields({k: v for k, v in report.items() if k not in ("root_causes", "not_causes")})
    return {
        "version": 1,
        "field": field,
        "has_preamble": bool(preamble.strip()),
        "preamble": lines,
        "items": items,
        "report": top,
    }


def _prepare(history, pending, prompt):
    # Bind the local edit and surrounding text to one copy. A caller may
    # still own mutable message dictionaries while reviewing a draft.
    if type(history) not in (list, tuple) or type(pending) is not dict:
        return None, None
    messages = [*history, pending]
    if not holmes_io._same_json(messages, messages):
        return None, None
    try:
        frozen = deepcopy(messages)
    except RuntimeError:
        return None, None
    block = frozen[-1]
    proposal = decision_qualification.preview(frozen[:-1], block, prompt=prompt)
    if not proposal or not holmes_io._same_json(frozen, [*history, pending]):
        return None, None
    return block, proposal


def inspect(history, pending, *, prompt):
    """Return coordinates and fixed categories for the current eligible preview only."""
    try:
        pending, proposal = _prepare(history, pending, prompt)
        return _context(pending, proposal) if proposal else None
    except dispatch_review._INVALID:
        return None
