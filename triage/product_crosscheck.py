"""Compare what a synthetic product-page probe observed with one projected trace.

Callers must preserve each outbound parent's binding to its HTTP response at the
client. A session alone, timestamps or row order cannot create this binding.
No service receipts, injection labels or backend credentials enter this reader.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .business_probe import DEFAULT_PRODUCT
from .product_probe import page_cards
from .product_review import review
from .product_spans import _GET, _LIST, _group

# Numeric values on the wire. The log regexp is a set of alternatives, not an enum.
_CODES = (
    "OK",
    "Canceled",
    "Unknown",
    "InvalidArgument",
    "DeadlineExceeded",
    "NotFound",
    "AlreadyExists",
    "PermissionDenied",
    "ResourceExhausted",
    "FailedPrecondition",
    "Aborted",
    "OutOfRange",
    "Unimplemented",
    "Internal",
    "Unavailable",
    "DataLoss",
    "Unauthenticated",
)
_BY_STAGE = {"list_rpc": _LIST, "detail_rpc": _GET}


@dataclass(frozen=True)
class ClientPage:
    parent: int = field(repr=False)
    http_status: int
    body: bytes = field(repr=False)
    session: str = field(repr=False)


def _inspect(decision, calls):
    # Exactly one list call on this route. A visible successful list rules
    # out a reported list failure even if the detail error span is absent.
    lists = [c["code"] for c in calls if c["method"] == _LIST]
    failed = sorted((c["method"], _CODES[c["code"]]) for c in calls if c["code"])
    candidate = _BY_STAGE.get(decision.stage)
    relevant = [(m, c) for m, c in failed if m in (_LIST, _GET)]
    # Pinned client's unary interceptor wraps the whole logical invocation.
    # Attempts emitted by other instrumentation cannot be substituted here.
    past_list = lists == [0] or sum(c["method"] == _GET for c in calls) > 1
    if len(lists) > 1 or len(relevant) > 1 or (relevant and decision.visible_cards):
        state = "conflict"
    elif not candidate:
        state = "log_inconclusive" if decision.stage != "conflict" else "conflict"
    elif (candidate == _LIST or any(m == _LIST for m, _ in relevant)) and past_list:
        # Only the primary item is fetched before a failed list call.
        state = "conflict"
    elif relevant and relevant != [(candidate, decision.rpc_code)]:
        state = "conflict"
    elif len(failed) != len(relevant):
        state = "other_failure"
    elif relevant:
        state = "compatible"
    elif candidate == _GET and past_list:
        state = "detail_log_only"
    else:
        state = "error_not_seen"
    return state, [{"method": m.split("/")[1], "code": code} for m, code in failed]


def crosscheck(pages: list[ClientPage], logs: bytes, batches, *, expected_cards: int) -> list[dict]:
    """Compare by parent in client order. Keep the log verdict distinct from dispatch."""
    if type(pages) is not list or not 1 <= len(pages) <= 128 or not all(type(p) is ClientPage for p in pages):
        raise ValueError("invalid client observations")
    decisions = [
        review(
            http_status=p.http_status,
            body=p.body,
            logs=logs,
            session=p.session,
            expected_cards=expected_cards,
        )
        for p in pages
    ]
    try:
        groups = _group(batches, [p.parent for p in pages])
    except ValueError:
        groups = [None] * len(pages)
    # A replayed response must not substantiate two different client parents.
    ids = [
        page_cards(p.body.decode("utf-8"), p.session, DEFAULT_PRODUCT)[0]
        if d.visible_cards is not None
        else None
        for p, d in zip(pages, decisions, strict=True)
    ]
    out = []
    for p, decision, group, request in zip(pages, decisions, groups, ids, strict=True):
        state, errors = "unlinked", None
        if group and request and ids.count(request) == 1:
            page, calls = group
            if page["bytes"] == len(p.body) and page["code"] == p.http_status:
                state, errors = _inspect(decision, calls)
        out.append(
            {
                "page": decision.status,
                "log_stage": decision.stage,
                "log_code": decision.rpc_code,
                "warning_line": decision.warning_line,
                "trace_errors": errors,
                "check": state,
                "handoff": _BY_STAGE[decision.stage].split("/")[1]
                if state in ("compatible", "detail_log_only")
                else None,
            }
        )
    return out
