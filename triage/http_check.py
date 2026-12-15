"""Compare two joins to the same synthetic server requests without a session oracle."""

from __future__ import annotations

from triage import http_links, http_receipts, operation_log
from triage.http_links import Hop


class Disagreement(ValueError):
    """Both projections were valid individually but did not designate the same hops."""


def verify(tasks, spans, receipts, frontend, *, operations=None):
    """Require one matching directed path per operation, including intermediate 302s.

    Frontend entries are (projected span ID, projected request ID, HTTP hop).
    No order, timestamp or user identity is required in that export. The result
    points to the supplied OTLP list. Optional incoming operation tags
    must also match the same client receipts. No write verdict follows.
    """
    traced = http_links.link(tasks, spans)
    if type(frontend) is not list or len(frontend) != len(spans):
        raise ValueError("incomplete frontend projection")
    keys = []
    entries = []
    for row in frontend:
        if type(row) is not tuple or len(row) != 3 or type(row[0]) is not str:
            raise ValueError("malformed frontend reference")
        span, response, hop = row
        keys.append(span)
        entries.append((response, hop))
    clients = [[Hop(r["method"], r["route"], r["status"]) for r in task] for task in tasks]
    returned = http_receipts.link(clients, receipts, entries)
    for task, other in zip(traced, returned, strict=True):
        for step, claim in zip(task, other, strict=True):
            expected = tuple(spans[i]["span_id"] for i in step.indices)
            observed = tuple(keys[i] for i in claim.indices)
            if expected != observed or step.server != claim.server:
                raise Disagreement("server paths disagree")
    if operations is not None:
        operation_log.corroborate(tasks, operations, receipts)
    return traced
