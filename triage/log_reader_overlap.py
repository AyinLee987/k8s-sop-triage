"""Match parsed rows across two reads of one Pod. A match does not identify an event."""

from __future__ import annotations

from collections import Counter

from triage import log_severity


def snapshot(reply, source, pod):
    """Keep local references to immutable fields before the in-place filter sort."""
    try:
        rows = reply.logs
        if not 0 < len(rows) <= log_severity._MAX_ROWS or source != ("read", len(rows), False, 0):
            return None
        label = pod + "/server"
        saved = []
        for row in rows:
            stamp, content = row.timestamp_ms, row.content
            if not (
                type(stamp) is int
                and stamp > 0
                and type(content) is str
                and 0 < len(content) <= log_severity._MAX_LINE
                and type(row.container) is str
                and row.container == label
            ):
                return None
            saved.append((row, stamp, content, label))
        return saved
    except Exception:  # noqa: BLE001 - missing optional fields do not invalidate a reader status
        return None


def measure(groups, logs, shown):
    """Called after source, size and filter counts are checked. Never export text or clocks."""
    try:
        if len(groups) != 2 or any(type(flag) is not bool or not saved for flag, saved in groups):
            return None
        sources = dict(groups)
        prior, default = sources[True], sources[False]
        if len(prior) + len(default) != len(logs) or len({id(row) for row in logs}) != len(logs):
            return None
        # Holmes concatenates previous then default, regardless of worker completion order.
        expected = [(item, flag) for flag in (True, False) for item in sources[flag]]
        expected.sort(key=lambda entry: entry[0][1])
        pending, visible = Counter(), Counter()
        pairs = shown_pairs = index = 0
        for row, ((owner, stamp, content, label), previous) in zip(logs, expected, strict=True):
            if not (
                row is owner
                and row.content is content
                and row.container == label
                and type(row.timestamp_ms) is int
                and row.timestamp_ms == stamp
            ):
                return None
            key = (stamp, content)
            if previous:
                pending[key] += 1
            elif pending[key]:
                pending[key] -= 1
                pairs += 1
            if index < len(shown) and shown[index] is row:
                index += 1
                if previous:
                    visible[key] += 1
                elif visible[key]:
                    visible[key] -= 1
                    shown_pairs += 1
        if index == len(shown) and pairs:
            return {"pairs": pairs, "shown_pairs": shown_pairs}
    except Exception:  # noqa: BLE001 - an unsupported merge must drop only the extra counts
        return None
    return None
