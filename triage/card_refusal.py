"""Recognize the pinned Boutique payment failure without retaining arbitrary error text."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from triage.frontend_events import app_source, error_level
from triage.log_time import timestamp_ns

# Only the known wrapping chain can precede the RPC error. An unrelated
# timeout may itself quote the entire policy, including its Code(400).
_DETAIL = re.compile(
    r"(?:(?:failed to complete the order: rpc error: code = Internal desc = )?"
    r"failed to charge(?: card)?:(?: could not charge the card:)?\s+)?"
    r"rpc\s+(?:error:\s*code\s*=\s*)?Code\(400\)\s+(?:desc\s*=\s*)?(?:Sorry,\s*we\s+)?"
    r"cannot process visa_electron credit cards\.\s*Only VISA (?:or|and) MasterCard is accepted\.?\s*",
    re.IGNORECASE | re.ASCII,
)
# The monitor also consumes abbreviated frontend fixtures from before the
# detailed RPC format. The visible-evidence reader requires the full detail.
_SHORT = re.compile(
    r"(?:failed to charge card: )?(?:Sorry, we )?cannot process visa_electron credit cards\.?",
    re.IGNORECASE | re.ASCII,
)


def reason_matches(reason, *, abbreviated=False):
    return isinstance(reason, str) and bool(
        _DETAIL.fullmatch(reason) or (abbreviated and _SHORT.fullmatch(reason))
    )


def within_request(started_error, completed, ms):
    """The frontend truncates elapsed time to milliseconds."""
    return 0 <= completed - started_error < (ms + 1) * 1_000_000


@dataclass(frozen=True, repr=False)
class _Refusal:
    session: str
    method: str
    at: int | None


def _candidate(row, path, keyed):
    session = row.get("session", "")
    method = row.get("http.req.method", "")
    at = timestamp_ns(row.get("timestamp"))
    if (
        not app_source(row)
        or not error_level(row)
        or row.get("http.req.path", None if keyed else path) != path
        or not isinstance(session, str)
        or session.strip() != session
        or ("http.req.method" in row and method != "POST")
        or ("timestamp" in row and at is None)
        or str(row.get("http.resp.status", 500)) != "500"
        or not reason_matches(row.get("error"), abbreviated=True)
    ):
        return None
    return _Refusal(session, method, at)


def _matches(error, request):
    if error is None or (error.session, error.method) != (request.session, request.method):
        return False
    if error.at is None or request.end_ns is None:
        return error.at is request.end_ns
    return within_request(error.at, request.end_ns, request.took_ms)


class Errors:
    """Track conflicting evidence within one fixed window, never carry positive credit between polls."""

    def __init__(self):
        self._known: dict[str, _Refusal | None] = {}
        self._failed: dict[str, set[str]] = {}

    def disqualify(self, ids):
        for key in ids:
            self._known[key] = None

    def contradicts(self, row):
        # The frontend emits "request error" when rendering an HTTP error
        # page. A subsequent successful completion cannot validate that ID.
        if row.request_id not in self._failed:
            return False
        expected = self._failed[row.request_id]
        return row.status < 400 or bool(expected - {str(row.status)})

    def count(self, checkout, errors, orders):
        current = set()
        legacy = Counter()
        for req_id, row in errors:
            error = _candidate(row, checkout, bool(req_id))
            if req_id:
                current.add(req_id)
                if app_source(row) and error_level(row):
                    expected = self._failed.setdefault(req_id, set())
                    if "http.resp.status" in row:
                        expected.add(str(row["http.resp.status"]))
                if self._known.setdefault(req_id, error) != error:
                    self._known[req_id] = None
            elif error is not None:
                legacy[error] += 1

        failed = [r for r in orders if r.status == 500]
        if current or any(r.request_id for r in orders):
            matches = sum(r.request_id in current and _matches(self._known[r.request_id], r) for r in failed)
            return matches, 0

        # No IDs in this legacy poll. Estimate by count only within identical
        # contexts; do not infer a link across sessions or distinct timestamps.
        completions = Counter(_Refusal(r.session, r.method, r.end_ns) for r in failed)
        approximate = sum((legacy & completions).values())
        return approximate, approximate
