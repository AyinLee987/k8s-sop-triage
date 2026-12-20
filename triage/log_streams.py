"""Validate reader boundaries before the pinned merger drops single-stream labels."""

from __future__ import annotations

from operator import itemgetter

from triage import log_reader_overlap, log_severity


def _check(value):
    if not value:
        raise ValueError("inconsistent stream evidence")


def snapshot(reply, source, previous, pod):
    """Capture only reference tuples for this filter call. Never inspect error-channel text."""
    try:
        status, count, multi, code = source
        _check(type(previous) is bool and type(multi) is bool and type(code) is int)
        _check(type(count) is int and count == len(reply.logs) and 0 <= count <= log_severity._MAX_ROWS)
        if status == "failed":
            _check(code != 0 and not count and not multi)
            return previous, source, ()
        _check(status == "read" and code == 0)
        allowed = (pod + "/server", pod + "/log-shipper")
        rows = []
        labels = set()
        size = 0
        for row in reply.logs:
            label, stamp, content = row.container, row.timestamp_ms, row.content
            _check(type(label) is str and label in allowed and type(stamp) is int and stamp > 0)
            _check(type(content) is str and 0 < len(content) <= log_severity._MAX_LINE)
            size += len(content)
            _check(size <= log_severity._MAX_CHARS and content.splitlines() == [content])
            labels.add(label)
            rows.append((row, stamp, label, content))
        _check(multi == (len(labels) > 1))
        return previous, source, tuple(rows)
    except Exception:  # noqa: BLE001 - observing never changes a real reader result
        return None


def capture(reply, source, previous, pod):
    """An intact server-only group already contains all fields needed for a later comparison."""
    group = log_reader_overlap.snapshot(reply, source, pod, previous=previous)
    return (group, None) if group is not None else (None, snapshot(reply, source, previous, pod))


def includes_helper(streams, logs, pod):
    if not streams:
        return False
    helper = pod + "/log-shipper"
    return any(r.container == helper for r in logs) or any(
        item and any(row[2] == helper for row in item[2]) for item in streams
    )


def verify(streams, reads, logs, shown, *, server_groups=()):
    """Certify only two warnings. Do not infer which stream failed from a process error."""
    # Only a proven helper label requires bringing in a single-stream peer.
    streams = list(streams)
    for group in server_groups:
        if group is None:
            continue
        previous, label, saved = group
        _check(all(flag is previous and row.container == label for row, _, _, flag in saved))
        rows = tuple((row, stamp, row.container, content) for row, stamp, content, _ in saved)
        streams.append((previous, ("read", len(rows), False, 0), rows))
    _check(len(streams) == 2 and len(reads) == 2 and all(streams))
    groups = {prior: rows for prior, _, rows in streams}
    _check(groups.keys() == {True, False})
    _check({prior: source for prior, source, _ in streams} == dict(reads))
    merged = groups[True] + groups[False]
    _check(len(merged) == len(logs) and len({id(r) for r in logs}) == len(logs))
    _check(sum(len(item[3]) for item in merged) <= log_severity._MAX_CHARS)
    position = 0
    for actual, (original, stamp, label, content) in zip(
        logs, sorted(merged, key=itemgetter(1)), strict=True
    ):
        _check(actual is original and actual.content is content and actual.container is label)
        _check(type(actual.timestamp_ms) is int and actual.timestamp_ms == stamp)
        if position < len(shown) and actual is shown[position]:
            position += 1
    _check(position == len(shown))
    prefixed = any(src[2] for _, src in reads)
    if any(src[0] == "failed" for _, src in reads):
        return ("partial" if prefixed else "helper"), prefixed
    _check(not prefixed and groups[True] and groups[False])
    _check(groups[True][0][2] != groups[False][0][2])
    return "different", False
