"""Confine synthetic quote lookup and evidence review to one live Go panel.

This is an in-process misuse guard. It is not authentication for an external
collector. Only capture() opens a source. A detached JSON document is never
accepted by the review API, even if it matches an earlier response byte for byte.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from threading import RLock

from experiments.business import quote_batch
from scripts import quote_batch_trial, quote_inquiry_trial, quote_probe_dispatch
from triage import (
    holmes_io,
    quote_batch_review,
    quote_grouped,
    quote_statement,
)


def _require(ok):
    if not ok:
        raise ValueError("invalid quote capture")


@dataclass(frozen=True, slots=True, eq=False)
class Receipt:
    """Opaque local reference. Equality by identity, never by call number."""

    call: int
    size: int


@dataclass(frozen=True, slots=True)
class Progress:
    """Session totals exclude the initial frontend log read."""

    stop: str
    calls: int
    checked: int
    check: quote_statement.Check
    receipts: tuple[Receipt, ...]


@dataclass(frozen=True, slots=True)
class ReportProgress:
    """Every check refers to the same final receipts, even after a partial review."""

    stop: str
    calls: int
    checked: int
    checks: tuple[quote_statement.Check, ...]
    receipts: tuple[Receipt, ...]


class _Panel:
    """Single owner of both the reader and the verified tool transcript."""

    def __init__(self, api, logs, panel, *, grouped):
        _require(type(grouped) is bool)
        current = deepcopy(panel)
        self._grouped = grouped
        self._read = quote_batch_trial._reader(current)
        self._session = session = quote_probe_dispatch.BatchSession(api, logs, current["lines"])
        session.frontend()
        self._first = deepcopy(session.messages)
        targets = quote_batch_trial._positions(self._first)
        _require(len(targets) == len(current["observations"]))
        self._targets = {t.request: t for t in targets}
        _require(len(self._targets) == len(targets))
        self._remaining = set(self._targets)
        self._keys = ()
        self._refs = (Receipt(1, quote_inquiry_trial._bytes(session)),)
        self._lock = RLock()
        self._ready = True
        self._remember()

    def _remember(self):
        session = self._session
        calls = len(self._refs)
        _require(session.reads == len(session.history) == calls)
        _require(len(session.messages) == 2 * calls)
        _require(holmes_io._same_json(self._first, session.messages[:2]))
        _require(session.messages[-2]["tool_calls"][0]["id"] == f"q{calls}")
        self._saved = deepcopy([session.history, session.messages])

    def _intact(self):
        return (
            self._ready
            and self._session.reads == len(self._refs)
            and holmes_io._same_json(self._saved, [self._session.history, self._session.messages])
        )

    @property
    def requests(self):
        return tuple(self._targets)

    @property
    def receipts(self):
        with self._lock:
            _require(self._intact())
            return self._refs

    def _fetch(self, keys):
        payload = self._read(keys)
        return quote_grouped.pack(keys, payload) if self._grouped else payload

    def probe(self, ids):
        """Return a detached display copy. Never re-ingest it for review."""
        with self._lock:
            _require(self._intact())
            _require(type(ids) is tuple and 1 <= len(ids) <= 64)
            _require(all(type(k) is str and k in self._remaining for k in ids))
            _require(len(ids) == len(set(ids)))
            # Any dispatch failure invalidates the whole sequence. Do not
            # reuse the preceding prefix or renumber a subsequent success.
            self._ready = False
            session = self._session
            result = session.batch(list(ids), self._fetch)
            _require(holmes_io._same_json(self._saved, [session.history[:-1], session.messages[:-2]]))
            plain = quote_grouped.unpack(list(ids), result)[0] if self._grouped else result
            _require(quote_batch_review.review(tuple(self._targets[k] for k in ids), plain))
            self._keys += (ids,)
            self._remaining.difference_update(ids)
            self._refs += (Receipt(len(self._refs) + 1, quote_inquiry_trial._bytes(session)),)
            self._remember()
            self._ready = True
            return deepcopy(result)

    def _use(self, fn, block, refs):
        with self._lock:
            if type(refs) is not tuple or len(refs) != len(self._refs) or not self._intact():
                return None
            if any(a is not b for a, b in zip(refs, self._refs, strict=True)):
                return None
            # Use the exact data verified against the visible tool response.
            history, messages = self._saved
            batches = tuple(
                (keys, holmes_io.parse_object(call["result"]["data"]))
                for keys, call in zip(self._keys, history[1:], strict=True)
            )
            return fn(block, messages[:2], batches, grouped=self._grouped)

    def inspect(self, block, refs):
        return self._use(quote_statement.inspect, block, refs)

    def preview(self, block, refs):
        return self._use(quote_statement.preview, block, refs)

    def inspect_report(self, block, refs):
        return self._use(quote_statement.inspect_report, block, refs)

    def preview_report(self, block, refs):
        return self._use(quote_statement.preview_report, block, refs)

    def verify(self, block, refs, *, batch_size, max_calls, max_requests):
        """Check one scoped assertion in this local capture until decided or limited.

        Budgets are cumulative across manual probes and prior verify calls.
        Repeating a budget never replenishes it. Every completed batch is
        inspected before another is sent. A failed dispatch invalidates this
        session through probe(), with no retry.
        """
        result = self._verify(block, refs, batch_size, max_calls, max_requests, single=True)
        if result is None:
            return None
        return Progress(result.stop, result.calls, result.checked, result.checks[0], result.receipts)

    def verify_report(self, block, refs, *, batch_size, max_calls, max_requests):
        """Review all matched evidence in one cause with one cumulative budget."""
        return self._verify(block, refs, batch_size, max_calls, max_requests, single=False)

    def _verify(self, block, refs, batch_size, max_calls, max_requests, *, single):
        if (
            not all(type(n) is int and n >= 0 for n in (batch_size, max_calls, max_requests))
            or not 1 <= batch_size <= 64
        ):
            return None
        with self._lock:
            try:
                if type(block) is not dict or not holmes_io._same_json(block, block):
                    return None
                report = deepcopy(block)
            except (RecursionError, ValueError, OverflowError):
                return None
            checks = self.inspect_report(report, refs)
            if not checks or (single and len(checks) != 1):
                return None
            while True:
                checked = len(self._targets) - len(self._remaining)
                calls = len(self._keys)
                if all(check.state != "unknown" for check in checks):
                    stop = "decided"
                elif not self._remaining:
                    stop = "exhausted"
                elif calls >= max_calls or checked >= max_requests:
                    stop = "budget"
                else:
                    size = min(batch_size, max_requests - checked)
                    ids = tuple(k for k in self._targets if k in self._remaining)[:size]
                    self.probe(ids)
                    # Later probes may find a witness earlier in frontend order
                    # than a manual read. Refresh even already refuted claims.
                    checks = self.inspect_report(report, self._refs)
                    _require(checks is not None)
                    continue
                return ReportProgress(stop, calls, checked, checks, self._refs)


def _sessions(api, logs, panels, *, grouped):
    quote_batch._validate(panels)
    return tuple(_Panel(api, logs, panel, grouped=grouped) for panel in panels)


def capture(api, logs, source, *, grouped=True):
    """Open independent sessions directly from a freshly verified Go run."""
    return _sessions(api, logs, quote_batch.capture(source), grouped=grouped)
