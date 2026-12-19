"""Index visible GET /cart completions without conflating requests, pages or attempts.

Request identifiers and payloads stay private. Later contradictions veto the
current view. They never rewrite decisions already made at earlier prefixes.
"""

from __future__ import annotations

from collections import Counter

from triage import (
    cart_rpc_review,
    log_funnel,
    log_preview,
    log_stages,
    query_arguments,
    query_review,
    tool_coach,
    turn_replay,
)
from triage import visible_failures as vf

_LOG = "fetch_pod_logs"
_INVALID = (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError, RecursionError)


def _veto_page(params, body):
    """Require the same frontend source and formatter, without assuming every row is in scope."""
    # The echo was verified against the unmodified call. Omitting the
    # optional exclusion must not hide a contradiction on a peer page.
    # This local default never admits that page as a positive witness.
    if "exclude_filter" not in params:
        params = {**params, "exclude_filter": None}
    if log_stages._scope(params) != "frontend":
        return None
    counts = log_funnel.visible_totals(params, body)
    if not counts or counts["multiple_containers"]:
        return None
    text, _ = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if vf._single_origin(text, params):
        return params["pod_name"], text


def _page(req, reply, *, fill_log_default=False, veto_pages=None):
    fn = req["function"]
    if (
        fn["name"] != _LOG
        or reply.get("name") != _LOG
        or not query_arguments._unambiguous(req, reply)
        or any(x.get("images") not in (None, []) or x.get("data") not in (None, "") for x in (req, fn, reply))
        or reply.get("status", "success") != "success"
    ):
        return None
    params = query_review._object(fn["arguments"])
    state, body = turn_replay.visible_body(params, reply, _LOG)
    if state != "verified":
        return None
    # Validate the echo above against what was actually sent. Only a caller
    # checking the serializer's optional null may fill this key for parsing.
    if fill_log_default and "exclude_filter" not in params:
        params = {**params, "exclude_filter": None}
    if not (page := cart_rpc_review._frontend_page(params, body)):
        if veto_pages is not None and (peer := _veto_page(params, body)):
            veto_pages.append(peer)
        return None
    text, counts = page
    if not vf._single_origin(text, params):
        return None
    return params, body, text, counts


def _reference(pos, obs):
    ref = {**pos, "completion_line": obs.completion_line}
    if obs.status == 500:
        state, rpc, code = cart_rpc_review._group(obs)
        if state == "caller":
            ref.update(error_line=obs.error_line, rpc=rpc, code=code)
    return ref


def _order(ref):
    return ref["visible_from"], ref["issued"], ref["completion_line"]


def _classify(status, refs):
    first = next((ref for ref in refs if "rpc" in ref), None)
    if first:
        return {"outcome": first["rpc"], "code": first["code"]}
    return {"outcome": {200: "http_200", 500: "unresolved_500"}.get(status, "other_http")}


def _gaps(groups, pages):
    # Include even an unrecognized or out-of-order error as a reason not to
    # suggest looking for an entirely absent line. Never turn it into a pair.
    gaps = []
    for key, row in groups.items():
        if row["outcome"] != "unresolved_500":
            continue
        refs = row["references"]
        issued = {r["issued"] for r in refs}
        errors = sorted(
            (
                {**pos, "error_line": page[key][vf._ERROR]}
                for pos, page, _ in pages
                if key in page and vf._ERROR in page[key]
            ),
            key=lambda r: (r["visible_from"], r["issued"]),
        )
        reason = "no_visible_error"
        if errors:
            reason = "same_page_unresolved" if any(r["issued"] in issued for r in errors) else "other_page"
        gaps.append({"state": reason, "completions": refs, "errors": errors})
    return sorted(gaps, key=lambda row: _order(row["completions"][0]))


def _read_pages(arrivals, *, fill_log_default=False, verify_rows=False):
    pages, veto_pages = [], []
    identities, facts, conflicts = {}, {}, set()
    for pos, req, reply in arrivals:
        try:
            source = _page(req, reply, fill_log_default=fill_log_default, veto_pages=veto_pages)
        except _INVALID:
            continue
        if not source:
            continue
        params, body, text, counts = source
        pod = params["pod_name"]
        if verify_rows:
            from triage import drift_log_followup

            # Contradictory or opaque filters cannot establish a positive
            # example. Preserve any identity conflicts with other pages.
            if not drift_log_followup.displayed(params, body, counts, quoted=True):
                veto_pages.append((pod, text))
                continue
        page = vf._collect(text, pod, pod, identities, facts, conflicts, check_start=True)
        pages.append((pos, page, counts))

    # Check peers after admission so order cannot affect which rows supply
    # facts. An unrelated conflict on a rejected page must not veto a burst.
    observed = facts
    if veto_pages and identities:
        seen, observed, vetoes = identities.copy(), facts.copy(), set()
        for pod, text in veto_pages:
            vf._collect(text, pod, pod, seen, observed, vetoes, check_start=True)
        conflicts.update(vetoes.intersection(identities))

    # A successful completion plus a request error for the same ID is
    # inconsistent for this frontend. Do not use either as a positive witness.
    for (key, kind), row in observed.items():
        if (
            key in identities
            and kind == vf._DONE
            and (key, vf._ERROR) in observed
            and str(row.get("http.resp.status")) == "200"
        ):
            conflicts.add(key)
    return pages, facts, conflicts


def _index(arrivals, *, gaps_only=False):
    pages, facts, conflicts = _read_pages(arrivals)
    groups = {}
    for pos, page, _ in pages:
        keys = {kinds[vf._DONE]: key for key, kinds in page.items() if vf._DONE in kinds}
        for obs in vf._observations(page, facts, conflicts):
            if (obs.method, obs.path) != ("GET", "/cart"):
                continue
            key = keys[obs.completion_line]
            row = groups.setdefault(key, {"http": obs.status, "references": []})
            row["references"].append(_reference(pos, obs))
    rows = list(groups.values())
    for row in rows:
        refs = row["references"]
        refs.sort(key=_order)
        row.update(_classify(row["http"], refs))
    if gaps_only:
        return _gaps(groups, pages)
    rows.sort(key=lambda r: _order(r["references"][0]))
    occurrences = sum(len(row["references"]) for row in rows)
    return {
        "verified_frontend_pages": len(pages),
        "omitted_pages": sum(counts["shown"] < counts["available"] for _, _, counts in pages),
        "page_request_pairs": occurrences,
        "distinct_requests": len(rows),
        "repeated_on_other_pages": occurrences - len(rows),
        "outcomes": dict(sorted(Counter(row["outcome"] for row in rows).items())),
        "requests": rows,
    }


def review(messages):
    """Inspect a prefix only. Empty results never certify the absence of a fault."""
    try:
        return _index(tool_coach._arrivals(messages, latest_only=False))
    except _INVALID:
        return None


def gaps(messages):
    """Distinguish missing, separated and unresolved same-page error records."""
    try:
        return _index(tool_coach._arrivals(messages, latest_only=False), gaps_only=True)
    except _INVALID:
        return None
