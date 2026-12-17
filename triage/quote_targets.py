"""Private, per-request quote citations at a decision boundary. No execution."""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import cart_request_review, quote_inquiry, tool_coach


@dataclass(frozen=True, slots=True)
class Group:
    decision: int
    issued: int
    targets: tuple[quote_inquiry.Target, ...] = field(repr=False)


def _refs(index):
    for row in index["requests"]:
        if row["outcome"] != "shippingservice.GetQuote" or row["code"] != "Unimplemented":
            continue
        # First actual same-page caller witness. A prior HTTP 500 alone
        # cannot start the clock. Also never promote a later copy.
        yield next(r for r in row["references"] if r.get("rpc") == row["outcome"] and r["code"] == row["code"])


def _groups(messages):
    if not messages or messages[-1]["role"] != "tool":
        return ()
    latest = tool_coach._arrivals(messages)
    pages = {}
    for pos, req, reply in latest:
        if req["function"]["name"] == "fetch_pod_logs":
            pages[pos["issued"]] = (pos, req, reply)
    if not pages:
        return ()
    # Historical conflicts veto both sides. Select only after reviewing
    # the full visible prefix, so order of parallel returns is immaterial.
    index = cart_request_review.review(messages)
    if not index:
        return ()
    wanted = {}
    for r in _refs(index):
        if r["issued"] in pages:
            wanted.setdefault(r["issued"], []).append(r)
    groups = []
    seen = set()
    for issued, refs in sorted(wanted.items()):
        pos, req, reply = pages[issued]
        params, _, body, _ = cart_request_review._page(req, reply)
        lines = body.splitlines()
        selected = []
        for ref in sorted(refs, key=lambda r: r["completion_line"]):
            if ref["visible_from"] != pos["visible_from"]:
                return ()
            target = quote_inquiry._from_page(params["pod_name"], lines, ref)
            if target.request in seen:
                return ()
            seen.add(target.request)
            selected.append(target)
        groups.append(Group(pos["visible_from"], issued, tuple(selected)))
    return tuple(groups)


def fresh(messages):
    """Return one coordinate per newly paired request, grouped by issuing tool call."""
    try:
        return _groups(messages)
    except cart_request_review._INVALID:
        return ()
