"""Compare two private Boutique captures without changing the HTTP recovery decision."""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace

from triage import observation_stats, remediate, traffic_scope
from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES
from triage.frontend_events import app_source
from triage.holmes_io import parse_object
from triage.log_time import timestamp_ns
from triage.product_review import ProductReview, review


@dataclass(frozen=True, repr=False)
class Window:
    """One isolated sandbox capture. Bounds come from the collector, never polling sleeps."""

    start_ns: int
    stop_ns: int
    logs: bytes
    session: str
    body: bytes
    http_status: int = 200
    expected_cards: int = 4
    product_id: str = DEFAULT_PRODUCT
    scope: str = remediate.NS


def _compatible(a, b):
    return (
        isinstance(a, Window)
        and isinstance(b, Window)
        and all(type(n) is int for n in (a.start_ns, a.stop_ns, b.start_ns, b.stop_ns))
        and 0 <= a.start_ns < a.stop_ns <= b.start_ns < b.stop_ns <= 2**63 - 1
        and a.session != b.session
        and a.scope == b.scope == remediate.NS
        and a.product_id == b.product_id
        and a.expected_cards == b.expected_cards
    )


def _request_ids(window, text):
    """Require one owner per ID, even for events that drop out of the user counters."""
    owners = {}
    probes = set()
    complete = set()
    # The user collector uses splitlines(), the page reviewer uses LF. Never
    # let a JSON string containing another line separator split one view only.
    lines = text.replace("\r\n", "\n")
    if any(c in lines for c in "\r\v\f\x1c\x1d\x1e\x85\u2028\u2029"):
        raise ValueError("ambiguous line boundaries")
    for line in lines.split("\n"):
        if not line.strip():
            continue
        row = parse_object(line)
        stamp = timestamp_ns(row.get("timestamp"))
        key = row.get("http.req.id")
        session, method, path = (row.get(k) for k in ("session", "http.req.method", "http.req.path"))
        if (
            stamp is None
            or not window.start_ns <= stamp < window.stop_ns
            or not app_source(row)
            or row.get("namespace", window.scope) != window.scope
            or row.get("app", "frontend") != "frontend"
            or not all(isinstance(v, str) and v and v.strip() == v for v in (key, session, method, path))
        ):
            raise ValueError("unbound frontend event")
        if row.get("message") == "request complete":
            complete.add(key)
        identity = session, method, path
        if owners.setdefault(key, identity) != identity:
            raise ValueError("conflicting request owners")
        if session.startswith(remediate.PROBE_SESSION_PREFIX):
            if session != window.session:
                raise ValueError("unexpected probe session")
            probes.add(key)
    if complete != owners.keys():
        raise ValueError("incomplete request")
    if len(probes) != 1:
        raise ValueError("expected one probe request")
    return owners.keys()


def _read(window):
    if not isinstance(window.logs, bytes) or len(window.logs) > 4 * MAX_BYTES:
        raise ValueError("unusable capture")
    text = window.logs.decode("utf-8")
    keys = _request_ids(window, text)
    # One immutable response, no Kubernetes client or poll history. Both
    # validators get exactly the same bytes, including the excluded probe.
    result = SimpleNamespace(ok=True, stdout=text)
    stats = remediate.observe(SimpleNamespace(_run=lambda *_: result), "", min_seconds=0, max_seconds=0)
    if not observation_stats.current(stats, traffic_scope.POLL_WAIT) or not remediate.reliable_observation(
        stats
    ):
        raise ValueError("incomplete HTTP observation")
    page = review(
        http_status=window.http_status,
        body=window.body,
        logs=window.logs,
        session=window.session,
        expected_cards=window.expected_cards,
        product_id=window.product_id,
    )
    return keys, stats, page


def _verified(page: ProductReview):
    # An RPC failure producing the expected zero cards cannot establish health.
    return page.stage == "no_warning_observed" or (
        page.stage in {"list_rpc", "detail_rpc"} and page.status == "violation"
    )


def _summary(page: ProductReview):
    return {
        "status": page.status,
        "reason": page.reason,
        "stage": page.stage,
        "visible_cards": page.visible_cards,
        "rpc_code": page.rpc_code,
    }


_TRANSITIONS = {
    ("violation", "ok"): "restored",
    ("violation", "violation"): "persistent",
    ("ok", "violation"): "regressed",
    ("ok", "ok"): "stable",
}


def compare(before: Window, after: Window) -> dict:
    """Replay a pair of single polls. Never infer that a repair caused a change."""
    report = {
        "state": "unverified",
        "transition": "unknown",
        "http": None,
        "before": None,
        "after": None,
        "after_disagreement": None,
    }
    if not _compatible(before, after):
        return report
    try:
        left, prior, first = _read(before)
        right, current, last = _read(after)
    except (ValueError, OverflowError, RecursionError):
        return report
    if left & right:
        return report
    recovered = observation_stats.recovered(current)
    report["http"] = {
        "before_requests": prior["requests"],
        "after_requests": current["requests"],
        "before_recovered": observation_stats.recovered(prior),
        "after_recovered": recovered,
        "improved": remediate.improved(prior, current),
    }
    report["before"], report["after"] = _summary(first), _summary(last)
    if _verified(last):
        report["after_disagreement"] = recovered and last.status == "violation"
        if _verified(first):
            report.update(state="checked", transition=_TRANSITIONS[first.status, last.status])
    return report
