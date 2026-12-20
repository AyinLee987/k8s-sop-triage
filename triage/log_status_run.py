"""Count prepared log notes in one ask. Never scan untrusted message text for markers."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar

from triage.holmes_io import valid_counter

MODE = "log_source_status_mode"
VALUE = "reader-status-fractional-v1"
SUMMARY = "log_source_status_counts"
FIELDS = frozenset((MODE, SUMMARY))
_ACTIVE = ContextVar("log_status_counts", default=None)


def prepared(notes, added):
    counts = _ACTIVE.get()
    if counts is not None:
        counts["turns"] += 1
        counts["notes"] += notes
        counts["bytes"] += added


@contextmanager
def record(entry):
    original = entry.write_json_file
    if _ACTIVE.get() is not None:
        raise ValueError("nested log status recording")
    counts = {"turns": 0, "notes": 0, "bytes": 0}

    def save(path, data):
        if FIELDS.intersection(data):
            raise ValueError("conflicting log status fields")
        return original(path, {**data, SUMMARY: counts.copy()})

    token = _ACTIVE.set(counts)
    try:
        entry.write_json_file = save
        try:
            yield
        finally:
            entry.write_json_file = original
    finally:
        _ACTIVE.reset(token)


def valid(data):
    counts = data.get(SUMMARY)
    if type(counts) is not dict or counts.keys() != {"turns", "notes", "bytes"}:
        return False
    if not all(valid_counter(v) for v in counts.values()):
        return False
    turns, notes, added = counts["turns"], counts["notes"], counts["bytes"]
    if turns == 0:
        return notes == added == 0
    total, calls = data.get("num_llm_calls"), data.get("tool_calls")
    return (
        valid_counter(total)
        and turns < total
        and turns <= notes <= added <= 1024 * turns
        and type(calls) is list
        and notes <= sum(type(c) is dict and c.get("tool_name") == "fetch_pod_logs" for c in calls)
    )
