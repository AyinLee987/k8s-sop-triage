"""A bounded, private signal from structured log levels, never from message text or outcomes."""

from __future__ import annotations

from triage.holmes_io import parse_object

_MAX_ROWS = 50_000
_MAX_CHARS = 8 * 1024 * 1024
_MAX_LINE = 16_384
_MAX_DEPTH = 32
_ALERT = frozenset({"warn", "warning", "error", "fatal", "critical", "panic"})
_OTHER = frozenset({"trace", "debug", "info", "notice"})
_KEYS = ("level", "severity")


def _too_deep(line):
    """Bound nesting before decoding. Leave actual JSON validation to the decoder."""
    if line.count("[") + line.count("{") <= _MAX_DEPTH:
        return False
    depth = 0
    quoted = escaped = False
    for char in line:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > _MAX_DEPTH:
                return True
        elif char in "]}":
            depth -= 1
            if depth < 0:
                return True
    return False


def _group(line):
    if len(line) > _MAX_LINE or line.splitlines() != [line] or _too_deep(line):
        return "unknown"
    try:
        data = parse_object(line)
    except (ValueError, RecursionError, OverflowError):
        return "unknown"
    # Accept one canonical top-level key. A second spelling may conflict,
    # even when the JSON decoder considers the two keys distinct.
    keys = [key for key in data if key.strip().casefold() in _KEYS]
    if len(keys) != 1 or keys[0] not in _KEYS:
        return "unknown"
    level = data[keys[0]]
    if not isinstance(level, str) or not level.isascii():
        return "unknown"
    name = level.lower()
    if name in _ALERT:
        return "alert"
    return "other" if name in _OTHER else "unknown"


def summarize(lines):
    """Count one already scoped group of row occurrences. Never return a partial scan.

    True means a recognized warning or more severe level occurs. False only
    describes levels. Unknown rows are never treated as ordinary levels.
    """
    if isinstance(lines, (str, bytes, dict)):
        return None
    counts = {"alert": 0, "other": 0, "unknown": 0}
    total = 0
    for position, line in enumerate(lines, 1):
        if type(line) is not str or position > _MAX_ROWS:
            return None
        total += len(line)
        if total > _MAX_CHARS:
            return None
        counts[_group(line)] += 1
    if not any(counts.values()):
        return None
    hint = True if counts["alert"] else None if counts["unknown"] else False
    return {**counts, "hint": hint}
