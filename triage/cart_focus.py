"""Private, unexecuted request-ID preview and verification of a single later lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from triage import (
    cart_gap_coach,
    cart_lookup_clock,
    cart_request_review,
    holmes_io,
    tool_coach,
    visible_failures,
)


@dataclass(frozen=True)
class Preview:
    """Only the coordinates may be published. Never log or persist params."""

    issued: int
    completion_line: int
    params: dict = field(repr=False)


@dataclass(frozen=True)
class GroupPreview:
    """One page only. The caller must explicitly choose any change to the row cap."""

    issued: int
    completion_lines: tuple[int, ...]
    params: dict = field(repr=False)


def _pattern(keys):
    expr = "|".join(re.escape(k) for k in keys)
    if len(keys) > 1:
        expr = "(?:" + expr + ")"
    return r'(?-i:"http\.req\.id"[ \t]*:[ \t]*"' + expr + r'")'


def _targets(messages, issued, one=None):
    note = cart_gap_coach.advise(messages)
    if not note or type(issued) is not int:
        return None
    wanted = sorted(r["completion_line"] for refs in note["requests"] for r in refs if r["issued"] == issued)
    if one is not None:
        if type(one) is not int or one not in wanted:
            return None
        wanted = [one]
    if not wanted:
        return None
    for pos, req, reply in tool_coach._arrivals(messages):
        if pos["issued"] != issued:
            continue
        params, _, text, _ = cart_request_review._page(req, reply)
        rows = text.splitlines()
        originals = {}
        keys = set()
        for line in wanted:
            raw = rows[line - 1].removeprefix(params["pod_name"] + "/server: ")
            key = holmes_io.parse_object(raw)["http.req.id"]
            if not visible_failures._ID.fullmatch(key) or key in keys:
                return None
            if not re.search(_pattern([key]), raw, re.IGNORECASE):
                return None
            originals[line] = raw
            keys.add(key)
        return params, originals, keys
    return None


def _selection(messages, issued, one=None):
    selected = _targets(messages, issued, one)
    if not selected:
        return None
    params, originals, keys = selected
    if sum(map(len, keys)) > 1024:
        return None
    pattern = _pattern(sorted(keys))
    if len(pattern) > 1024:
        return None
    return params, originals, pattern


def _target(messages, issued, line):
    if type(line) is not int:
        return None
    if selected := _selection(messages, issued, line):
        params, originals, pattern = selected
        return params, originals[line], pattern
    return None


def preview(messages, issued, completion_line):
    """Build from a cited failure only. No automatic dispatch or expansion of the time range."""
    try:
        selected = _target(messages, issued, completion_line)
        if selected:
            params, _, pattern = selected
            if type(params["limit"]) is int and params["limit"] >= 2:
                return Preview(issued, completion_line, {**params, "filter": pattern, "exclude_filter": None})
    except cart_request_review._INVALID:
        return None
    return None


def group_size(messages, issued):
    """Two lines per target is a necessary lower bound, never a coverage guarantee."""
    try:
        if selected := _selection(messages, issued):
            params, originals, _ = selected
            cap = params["limit"]
            needed = 2 * len(originals)
            return {
                "issued": issued,
                "targets": len(originals),
                "minimum": needed,
                "limit": cap,
                "too_small": cap < needed if type(cap) is int else None,
            }
    except cart_request_review._INVALID:
        return None
    return None


_EVENTS = (visible_failures._START, visible_failures._ERROR, visible_failures._DONE)


def _events_pattern(pattern):
    # Anchored, independent tests work in either field order without
    # interpolating a saved expression. Holmes filters each line with
    # Python re.IGNORECASE. Keep both field tests case-sensitive.
    events = "|".join(_EVENTS)
    return r"\A(?=.*" + pattern + r').*(?-i:"message"[ \t]*:[ \t]*"(?:' + events + r')")'


def group_preview(messages, issued, *, limit=None, events_only=False):
    """One private query for all cited completions. Optionally restrict to request boundaries."""
    if type(events_only) is not bool:
        return None
    try:
        selected = _selection(messages, issued)
        if selected:
            params, originals, pattern = selected
            cap = params["limit"] if limit is None else limit
            if events_only:
                pattern = _events_pattern(pattern)
                if len(pattern) > 1024 or not _matches(
                    originals.values(), pattern, originals, events_only=True
                ):
                    return None
            if type(cap) is int and cap >= 2 * len(originals):
                query = {**params, "filter": pattern, "exclude_filter": None, "limit": cap}
                return GroupPreview(issued, tuple(originals), query)
    except cart_request_review._INVALID:
        return None
    return None


def _page_conflicts(text, pod):
    """Reject repeated event markers per request on this receipt alone."""
    conflicts = set()
    visible_failures._collect(text, pod, pod, {}, {}, conflicts, check_start=True, single_stream=True)
    return conflicts


def _followup(messages, extra, *, clocks, require_unique):
    if (
        clocks is None
        or not isinstance(extra, (tuple, list))
        or len(extra) != 2
        or extra[0]["role"] != "assistant"
        or len(extra[0]["tool_calls"]) != 1
        or extra[1]["role"] != "tool"
        or extra[0]["tool_calls"][0]["id"] != extra[1]["tool_call_id"]
    ):
        return None
    combined = [*messages, *extra]
    ((pos, req, reply),) = tool_coach._arrivals(combined)
    source = cart_request_review._page(req, reply)
    if not source:
        return None
    params, _, text, _ = source
    # For moving or unbounded lookups these APIs only check the visible pair.
    if cart_lookup_clock.fixed(params) and not cart_lookup_clock.guard(source, pos, clocks):
        return None
    prefix = params["pod_name"] + "/server: "
    lines = [line.removeprefix(prefix) for line in text.splitlines()]
    conflicts = _page_conflicts(text, params["pod_name"]) if require_unique else set()
    return pos["issued"], params, lines, cart_request_review.review(combined), conflicts


def _pairs(view, issued, originals, later, lines, *, conflicts=()):
    pairs = {}
    if not view:
        return pairs
    for row in view["requests"]:
        prior = next((r["completion_line"] for r in row["references"] if r["issued"] == issued), None)
        if prior not in originals:
            continue
        if conflicts and holmes_io.parse_object(originals[prior])["http.req.id"] in conflicts:
            continue
        for ref in row["references"]:
            if (
                ref["issued"] == later
                and "rpc" in ref
                and originals[prior] == lines[ref["completion_line"] - 1]
            ):
                pairs[prior] = ref
    return pairs


def _matches(lines, pattern, originals, *, events_only=False):
    # A changed limit does not excuse a mismatch or a nested identifier.
    keys = {holmes_io.parse_object(x)["http.req.id"] for x in originals.values()}
    for line in lines:
        row = holmes_io.parse_object(line)
        if not re.search(pattern, line, re.IGNORECASE) or row.get("http.req.id") not in keys:
            return False
        if events_only and row.get("message") not in _EVENTS:
            return False
    return True


def _link(messages, issued, line, extra, *, require_unique):
    selected = _target(messages, issued, line)
    if not selected:
        return None
    old, raw, pattern = selected
    target = GroupPreview(issued, (line,), old)
    clocks = cart_lookup_clock.source_clocks(messages, (target,))
    result = _followup(messages, extra, clocks=clocks, require_unique=require_unique)
    if not result:
        return None
    later, params, lines, view, conflicts = result
    for k in ("pod_name", "namespace", "start_time", "end_time"):
        if not holmes_io._same_json(old[k], params[k]):
            return None
    same_query = holmes_io._same_json(params, {**old, "filter": pattern, "exclude_filter": None})
    if params["filter"] == pattern and not _matches(lines, pattern, {line: raw}):
        return None
    if ref := _pairs(view, issued, {line: raw}, later, lines, conflicts=conflicts).get(line):
        return {
            "original": {"issued": issued, "completion_line": line},
            "later": ref,
            "uses_id_filter": same_query,
        }
    return None


def link_group(messages, issued, extra, *, limit=None, events_only=False, require_unique=False):
    """With require_unique, repeated markers on this follow-up leave that target unresolved."""
    if type(require_unique) is not bool:
        return None
    try:
        plan = group_preview(messages, issued, limit=limit, events_only=events_only)
        if not plan:
            return None
        clocks = cart_lookup_clock.source_clocks(messages, (plan,))
        result = _followup(messages, extra, clocks=clocks, require_unique=require_unique)
        if not result:
            return None
        later, params, lines, view, conflicts = result
        if not view or not holmes_io._same_json(plan.params, params):
            return None
        _, originals, _ = _selection(messages, issued)
        if not _matches(lines, plan.params["filter"], originals, events_only=events_only):
            return None
        pairs = _pairs(view, issued, originals, later, lines, conflicts=conflicts)
        return {
            "issued": issued,
            "followup": later,
            "recovered": [{"line": i, "later": pairs[i]} for i in originals if i in pairs],
            "unresolved": [i for i in originals if i not in pairs],
        }
    except cart_request_review._INVALID:
        return None


def link(messages, issued, completion_line, extra, *, require_unique=False):
    """Optionally require unique visible markers. A match cannot prove identical backend snapshots."""
    if type(require_unique) is not bool:
        return None
    try:
        return _link(messages, issued, completion_line, extra, require_unique=require_unique)
    except cart_request_review._INVALID:
        return None
