"""Choose evidence for one visible GetQuote failure, within one trusted local capture.

Only the collector can verify a physical link. These functions do not join
records from different runs or accept a trace or report as a lookup key.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import cart_request_review, holmes_io, quote_receiver, tool_coach

PAGES = {
    "entry": ("registered", "intercepted", "handled"),
    "returns": ("method_return", "dispatch_return"),
    "client": ("inner_client",),
}
ALL = tuple(name for fields in PAGES.values() for name in fields)
COMMON = ("bound", "single", "tap", "caller")
_UN = "Unimplemented"


@dataclass(frozen=True, slots=True)
class Target:
    request: str = field(repr=False)
    error_line: int
    completion_line: int


def _from_page(pod, lines, ref):
    err, done = ref["error_line"], ref["completion_line"]
    error, completion = (
        holmes_io.parse_object(lines[i - 1].removeprefix(f"{pod}/server: ")) for i in (err, done)
    )
    if error["http.req.id"] != completion["http.req.id"]:
        raise ValueError("incompatible quote request")
    return Target(completion["http.req.id"], err, done)


def target(messages):
    """Inspect only the single initial visible exchange, before any proposed reads."""
    try:
        if len(messages) != 2 or len(messages[0]["tool_calls"]) != 1:
            return None
        index = cart_request_review.review(messages)
        if not index or index["verified_frontend_pages"] != 1:
            return None
        (ref,) = [
            r
            for row in index["requests"]
            for r in row["references"]
            if r.get("rpc") == "shippingservice.GetQuote" and r.get("code") == _UN
        ]
        ((_, req, reply),) = tool_coach._arrivals(messages)
        params, _, body, _ = cart_request_review._page(req, reply)
        return _from_page(params["pod_name"], body.splitlines(), ref)
    except (AttributeError, IndexError, KeyError, OverflowError, RecursionError, TypeError, ValueError):
        return None


def observations(selected, pages):
    """Review only separately authenticated responses within this capture.

    Missing returns do not imply that a method or interceptor was skipped.
    Requiring agreement with the frontend also rejects a bound success.
    """
    if type(selected) is not Target or type(pages) is not dict or not pages:
        return None
    if "all" in pages and len(pages) != 1:
        return None
    view = dict.fromkeys(ALL)
    for page, reply in pages.items():
        fields = ALL if page == "all" else PAGES.get(page)
        if type(page) is not str or not fields or type(reply) is not dict:
            return None
        if set(reply) != {"request", "page", *COMMON, *fields} or not all(type(k) is str for k in reply):
            return None
        if reply["page"] != page or reply["request"] != selected.request or reply["caller"] != _UN:
            return None
        view.update({k: reply[k] for k in (*COMMON, *fields)})
        # Check every assertion of identity, counts and return consistency.
        # A later valid flag cannot erase a previous invalid flag.
        note = quote_receiver.review(view)
        if note is None:
            return None
    return view


def evidence(selected, pages):
    view = observations(selected, pages)
    return quote_receiver.review(view) if view is not None else None


def located(note):
    """At least one observed failure boundary. Never claim a unique cause."""
    return bool(note and (note["reach"] == "unregistered" or note["events"]))


def propose(selected, pages):
    """Choose the next page from the evidence already displayed."""
    if type(selected) is not Target or type(pages) is not dict:
        return None
    if not pages:
        return "returns"
    note = evidence(selected, pages)
    if note is None or located(note) or "all" in pages:
        return None
    if "returns" not in pages:
        return "returns"
    # An OK dispatch warrants checking later client processing. Otherwise
    # first establish whether this receiver entered the requested method.
    order = ("client", "entry") if pages["returns"]["dispatch_return"] == "OK" else ("entry", "client")
    return next((p for p in order if p not in pages), None)
