"""One-use, batch-local window feedback for a host with verified log delivery.

Start after appending the assistant draft. Run invoke in each worker, accept on
the host after serialization, and input once just before the next model call.
"""

from __future__ import annotations

from copy import deepcopy

from triage import (
    dispatch_review,
    drift_prompt,
    holmes_io,
    log_delivery,
    log_source_capture,
    log_status_run,
    log_window_capture,
    log_window_delta,
)

_require = dispatch_review._require
_MARK = drift_prompt._WINDOW_GUIDE


def _bare(row):
    return {k: v for k, v in row.items() if k != "token_count"}


def _prefix(rows):
    return log_delivery._hash([_bare(row) for row in rows])


def _context_stamp(messages):
    """Only the host's token counter may fill in a cache during the limiter call."""
    _require(type(messages) is list)
    for row in messages:
        _require(type(row) is dict)
        _require("token_count" not in row or holmes_io.valid_counter(row["token_count"]))
    return _prefix(messages)


def _context_output(messages, stamp, result):
    _require(result.conversation_history_compacted is False)
    current = result.messages
    _require(stamp == _context_stamp(messages) == _context_stamp(current))
    _require(holmes_io._same_json(messages, current))
    return current


def _fractional(params):
    times = log_window_delta.requested(params)
    return times is not None and any(t % 1000 for t in times)


class _Host:
    """Hold references only for the lifetime of one batch. Never infer ownership from bytes."""

    def __init__(self, history, size):
        self.rows = history
        self.draft = history[size - 1]
        self.accepted = {}
        self.limited = False

    def __getstate__(self):
        raise TypeError("local batch evidence cannot be serialized")

    def positions(self, history, size):
        _require(history is self.rows and history[size - 1] is self.draft)
        positions = {id(history[i]): i for i in range(size, len(history))}
        return {key: positions[id(row)] for key, row in self.accepted.items()}


class WindowBatch:
    def __init__(self, history, *, fractional_only=False, source_status=False):
        self._scope = object()
        self._notes = {}
        self._start = self._host = None
        try:
            _require(type(fractional_only) is bool and type(source_status) is bool)
            self._sources = source_status
            self._mark = drift_prompt._READER_GUIDE if source_status else _MARK
            self._predicate = _fractional if fractional_only else None
            if not any(
                c["function"]["name"] == "fetch_pod_logs" for c in history[-1].get("tool_calls") or []
            ):
                return
            dispatch_review._inventory(history)
            self._start = (len(history), _prefix(history))
            self._host = _Host(history, len(history))
        except Exception:  # noqa: BLE001 - an unsupported draft cannot affect dispatch
            return

    def invoke(self, fn, *, tool_to_call, **kwargs):
        if self._start is None:
            return fn(tool_to_call=tool_to_call, **kwargs), None

        def run(request):
            return fn(tool_to_call=request, **kwargs)

        dispatch = log_delivery.dispatch_sources if self._sources else log_delivery.dispatch_if
        call, receipt = dispatch(self._predicate, run, tool_to_call)
        return call, (self._scope, receipt) if receipt else None

    def accept(self, call, ticket, message):
        """Bind the serialized tool message until the host consumes the batch."""
        if ticket is None or self._start is None:
            return
        try:
            owner, receipt = ticket
            _require(owner is self._scope and type(receipt) is log_delivery.Receipt)
            request = receipt._request()
            _require(request is not None)
            info = receipt.visible(request, call, message)
            _require(info and info["check"] == ("sources" if self._sources else "window"))
            description, extra = (
                log_source_capture.parts(info) if self._sources else (log_window_capture.describe(info), "")
            )
            key = receipt._request_digest
            _require(key not in self._notes and not self._host.limited)
            self._host.accepted[key] = message
            stream = self._sources and "streams" in info
            self._notes[key] = (log_delivery._hash(message), description, extra, stream)
        except Exception:  # noqa: BLE001 - conflicting evidence invalidates this batch
            self._start = self._host = None

    def limit(self, limiter, *, messages, **kwargs):
        """Run the trusted host limiter once. A copy may cross only this boundary."""
        host, self._host = self._host, None
        try:
            _require(self._start and self._notes and host and not host.limited)
            size = self._start[0]
            positions = host.positions(messages, size)
            stamp = _context_stamp(messages)
        except Exception:  # noqa: BLE001 - preserve context processing
            self._start = None
            return limiter(messages=messages, **kwargs)
        try:
            result = limiter(messages=messages, **kwargs)
        except BaseException:
            self._start = None
            raise
        try:
            rows = _context_output(messages, stamp, result)
            _require(self._start and host.positions(messages, size) == positions)
            moved = _Host(rows, size)
            moved.limited = True
            moved.accepted = {key: rows[i] for key, i in positions.items()}
            self._host = moved
        except Exception:  # noqa: BLE001 - omit all feedback on mismatches
            self._start = None
        return result

    def input(self, history, *, compacted, max_added_bytes=1024, existing=None):
        """Preserve host text and existing offsets before adding the entire new stream-warning group."""
        host, self._host = self._host, None
        start, self._start = self._start, None
        notes, self._notes = self._notes, {}
        base = history if existing is None else existing
        if compacted is not False or not start or not notes:
            return base
        try:
            _require(type(max_added_bytes) is int and 0 < max_added_bytes <= 1024)
            turn, issued = drift_prompt._checked_history(history)
            size, fingerprint = start
            positions = host.positions(history, size)
            _require(len(history) > size and _prefix(history[:size]) == fingerprint)
            _require(type(base) is list and len(base) == len(history))
            _require(holmes_io._same_json(history[:size], base[:size]))
            calls = {r["id"]: r["function"] for r in history[size - 1]["tool_calls"]}
            budget = max_added_bytes
            edits = {}
            stream_edits = {}
            stream_cost = extra_cost = 0
            for i in range(size, len(history)):
                row, current = history[i], base[i]
                _require(row["role"] == "tool")
                _require(holmes_io._same_json(_bare(row), {**_bare(current), "content": row["content"]}))
                _require(
                    current["content"].startswith(row["content"])
                    and _MARK not in current["content"]
                    and drift_prompt._READER_GUIDE not in current["content"]
                )
                prior = current["content"][len(row["content"]) :]
                if prior:
                    _require(any(prior.startswith("\n\n" + mark) for mark in drift_prompt._TEMPORARY_MARKS))
                    _require("token_count" not in current)
                else:
                    _require(holmes_io._same_json(row, current))
                budget -= len(prior.encode("utf8"))
                cid = row["tool_call_id"]
                fn = calls[cid]
                key = log_delivery._hash([cid, fn["name"], fn["arguments"]])
                if key not in notes:
                    continue
                digest, description, extra, stream = notes.pop(key)
                _require(positions[key] == i and digest == log_delivery._hash(_bare(row)))
                suffix = f"\n\n{self._mark}第 {turn} 轮 #{issued[cid]}。{description}"
                cost = len(suffix.encode("utf8"))
                if stream:
                    # Never leave a success claim without its cross-container qualification.
                    _require(not extra)
                    stream_cost += cost
                    stream_edits[i] = suffix, ""
                else:
                    budget -= cost
                    extra_cost += len(extra.encode("utf8"))
                    edits[i] = suffix, extra
            _require(not notes and budget >= 0)
            if stream_cost <= budget:
                budget -= stream_cost
                edits.update(stream_edits)
            if not edits:
                return base
            result = deepcopy(base)
            _require(result is not base and holmes_io._same_json(base, result))
            _require(host.positions(history, size) == positions)
            # Never displace a source failure, a time correction or an existing host annotation.
            for i, (suffix, extra) in edits.items():
                result[i]["content"] += suffix + (extra if extra_cost <= budget else "")
                result[i].pop("token_count", None)
            if self._sources:
                added = sum(
                    len(result[i]["content"][len(base[i]["content"]) :].encode("utf8")) for i in edits
                )
                log_status_run.prepared(len(edits), added)
            return result
        except Exception:  # noqa: BLE001 - keep the unmodified host input on any mismatch
            return base
