"""Link the loopback task manifest to frontend completion logs by operation.

The trusted projections must use the same trace-bound parent digest. The
frontend request ID distinguishes hops, but cannot authenticate their parent.
Swapping operation labels between compatible requests is undetectable here.
"""

from __future__ import annotations

from triage import http_links, http_receipts
from triage.http_links import Hop, Request

_REDIRECT = Hop("POST", "/cart", 302)
_ROUTES = {
    ("GET", "/product/0PUK6V6EV0"): "/product",
    ("GET", "/cart"): "/cart",
    ("POST", "/cart"): "/cart",
    ("POST", "/cart/checkout"): "/cart/checkout",
}


def project(row: dict) -> tuple[str, str, Hop]:
    """Reduce one complete frontend log line to the experiment's join fields."""
    if type(row) is not dict or row.get("message") != "request complete":
        raise ValueError("expected a frontend completion")
    operation = row.get("lab.operation")
    method = row.get("http.req.method")
    path = row.get("http.req.path")
    status = row.get("http.resp.status")
    if (
        not http_links._token(operation)
        or type(method) is not str
        or type(path) is not str
        or (method, path) not in _ROUTES
        or type(status) is not int
        or status not in ((302, 500) if (method, path) == ("POST", "/cart") else (200, 500))
    ):
        raise ValueError("invalid frontend completion")
    response = http_receipts.digest(row.get("http.req.id"))
    return operation, response, Hop(method, _ROUTES[method, path], status)


def link(tasks: list[list[dict]], entries: list[tuple[str, str, Hop]]) -> tuple[tuple[Request, ...], ...]:
    """Check complete operation groups and retain positions in the unsorted log."""
    keys, matched, used = http_links._manifest(tasks)
    if type(entries) is not list or not len(tasks) <= len(entries) <= 4 * len(tasks):
        raise ValueError("invalid operation log batch")

    groups = {parent: [] for _, parent in matched}
    frontend = []
    for entry in entries:
        if type(entry) is not tuple or len(entry) != 3:
            raise ValueError("invalid operation log entry")
        operation, response, hop = entry
        if type(operation) is not str or operation not in groups:
            raise ValueError("unclaimed operation")
        if type(response) is not str or response in used:
            raise ValueError("conflicting request identifier")
        group = groups[operation]
        if len(group) == 2:
            raise ValueError("extra operation hop")
        # Only a POST 302 can precede another hop in the same operation.
        # Keep the export untouched so indices address the original entries.
        if http_receipts._hop(hop) == _REDIRECT:
            group.insert(0, response)
        else:
            group.append(response)
        frontend.append((response, hop))

    clients = [[Hop(r["method"], r["route"], r["status"]) for r in task] for task in tasks]
    ordered = [[groups[parent] for _, parent in task] for task in keys]
    # Reuse the protocol and global request-ID checks, not response headers.
    return http_receipts.link(clients, ordered, frontend)


def corroborate(tasks, entries, receipts):
    """Verify the app's incoming operation tags against returned request IDs.

    This needs neither an OTLP receiver nor a server span ID. Receipt
    tokens here must come from the client, not the grouped frontend log.
    """
    groups = link(tasks, entries)
    clients = [[r.client for r in group] for group in groups]
    replies = http_receipts.link(clients, receipts, [(key, hop) for _, key, hop in entries])
    if replies != groups:
        raise ValueError("incoming operation and response disagree")
    return groups
