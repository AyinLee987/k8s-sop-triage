"""Check a fixed cart error against plain exclusion alternatives without running a saved expression."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    cart_quote,
    cart_rpc_review,
    frontend_events,
    log_control,
    log_funnel,
    log_pages,
    log_preview,
    log_stages,
    visible_failures,
)

_LITERAL = re.compile(r'[-A-Za-z0-9_ /:"]+')


def _terms(params):
    if log_stages._scope(params) != "frontend" or not log_control._identified(
        "boutique", params["pod_name"], "frontend"
    ):
        return None
    return _literal_branches(params["exclude_filter"])


def _literal_branches(value):
    if not value:
        return None
    terms = value.lower().split("|")
    if not value.isascii() or not all(_LITERAL.fullmatch(t) for t in terms):
        return None
    return terms


def inspect(params):
    """Request-only risk. Include filters, the clock and row existence are deliberately unknown."""
    if not (terms := _terms(params)):
        return None
    blocked = []
    # ASCII strings present in the pinned frontend's single-line error log.
    # Never concatenate separately encoded fields, or inspect the RPC description.
    for prefix, rpc in cart_quote._PREFIX.items():
        if any(t in "request error" or t in prefix + "rpc error: code = " for t in terms):
            blocked.append(rpc)
    if not blocked:
        return None
    return {"blocked": blocked, "ping_overlap": "ping" in terms}


def _other_routes(lines, pod):
    """Count only explicit non-cart GET error records. Do not infer a user or a matching completion."""
    conflicts, facts = set(), {}
    page = visible_failures._collect(lines, pod, pod, {}, facts, conflicts)
    routes = Counter()
    for request, kinds in page.items():
        if request in conflicts or "request error" not in kinds:
            continue
        error = facts[request, "request error"]
        if (
            error.get("http.req.method") != "GET"
            or not frontend_events.error_level(error, required=True)
            or not isinstance(error.get("error"), str)
            or not error["error"].strip()
        ):
            continue
        path = error.get("http.req.path")
        if path == "/":
            routes["home"] += 1
        elif isinstance(path, str) and re.fullmatch(r"/product/[A-Z0-9]{10}", path):
            routes["product"] += 1
    return dict(sorted(routes.items()))


def reply(params, body):
    """A gap is visible, but matching counts cannot reveal which records were excluded."""
    if not inspect(params) or not (counts := log_funnel.filtering(params, body)):
        return None
    lines, _ = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if not visible_failures._single_origin(lines, params) or not log_pages._frontend_scope(lines, params):
        return None
    # Only veto literal contradictions. Do not compile a historical filter.
    include = _literal_branches(params["filter"])
    exclude = _terms(params)
    for line in lines.splitlines():
        text = line.removeprefix(f"{params['pod_name']}/server: ").lower()
        if any(term in text for term in exclude) or (include and not any(term in text for term in include)):
            return None
    result = {"counts": counts}
    page = cart_rpc_review.reply(params, body)
    if not page:
        return result
    missing = sum(g["count"] for g in page["groups"] if g["state"] == "unpaired")
    if not missing:
        return result
    result["unpaired"] = missing
    result["other_get_errors"] = _other_routes(lines, params["pod_name"])
    return result
