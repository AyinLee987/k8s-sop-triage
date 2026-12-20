"""Verified later field observations in one Holmes prefix. No diagnosis or execution."""

from __future__ import annotations

import re

from triage import (
    endpoint_progress,
    endpoint_retry,
    holmes_io,
    log_arguments,
    log_funnel,
    log_preview,
    log_selection,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)


def _keep(recovered, origin, page, fields, missing, facts):
    """Keep the earliest best single page. Only identical field sets can share a tie."""
    if page["turn"] < origin["visible_from"]:
        return
    source = origin["issued"]
    visible = page["visible_from"]
    witness = {"issued": page["issued"], **facts}
    old = recovered.get(source)
    if old:
        rank = (len(missing), visible)
        previous = (len(old["missing"]), old["visible_from"])
        if rank >= previous:
            if rank == previous and fields == old["fields"] and missing == old["missing"]:
                old["issued"].append(page["issued"])
                old["pages"].append(witness)
            return
    recovered[source] = {
        "state": "partial" if missing else "full",
        "issued": [page["issued"]],
        "pages": [witness],
        "visible_from": visible,
        "fields": list(fields),
        "missing": list(missing),
    }


def _endpoints(messages, arrivals):
    updates = {
        pos["visible_from"] for pos, req, _ in arrivals if req["function"]["name"] == endpoint_retry._TOOL
    }
    decisions = (i for i, msg in enumerate(messages) if msg["role"] == "assistant")
    # Each update can repeat the whole group's history. Count only pages just seen.
    for turn, i in enumerate(decisions, 1):
        if turn not in updates:
            continue
        for group in endpoint_progress.at_decision(messages[:i]):
            for page in group["pages"]:
                if page["issued"] not in group["new_pages"]:
                    continue
                for origin in group["errors"]:
                    yield origin, page, page["fields"], page["missing"], {"ready_label": page["ready_label"]}


def _literal(value):
    # _scope permits only short, nonempty literal alternatives. Escape separately
    # to preserve that contract even if the request parser later expands.
    if value:
        return re.compile("|".join(re.escape(word) for word in value.split("|")), re.IGNORECASE)
    return None


def _log_page(params, reply):
    if not log_arguments._scope(params):
        return None
    return _visible_rows(params, reply)


def _visible_rows(params, reply, *, original=None):
    """Only after the caller has validated the literal grammar and request scope."""
    name = "fetch_pod_logs"
    if reply.get("name") != name or reply.get("status", "success") != "success":
        return None
    state, text = turn_replay.visible_body(params, reply, name)
    # Only the contradictory-filter follow-up supplies the original predicate.
    # Keep independent argument repair checks on the ordinary clock rules.
    if state != "verified" or not (
        totals := log_funnel.visible_totals(params, text, followup=original is not None)
    ):
        return None
    body, _ = log_preview.split_output(text.replace("\r\n", "\n").lstrip("\n"))
    include, exclude = _literal(params["filter"]), _literal(params["exclude_filter"])
    hits = 0
    for row in body.splitlines():
        content = log_selection._content(row, totals["multiple_containers"], params["pod_name"])
        if (
            not content
            or not content.strip()
            or (include and not include.search(content))
            or (exclude and exclude.search(content))
        ):
            return None
        if original is not None and original.search(content):
            hits += 1
    facts = {k: totals[k] for k in ("shown", "available", "multiple_containers")}
    if original is not None:
        facts["original_hits"] = hits
    return facts


def _logs(arrivals):
    origins = []
    for pos, request, reply in arrivals:
        fn = request["function"]
        if fn["name"] != "fetch_pod_logs":
            continue
        try:
            if not tool_retry_context._plain(request, reply):
                continue
            advice = tool_coach._log(pos, request, reply)
            if advice and advice.summary["code"] == "log_unquoted":
                origins.append((pos, advice.params))
                continue
            params = query_review._object(fn.get("arguments"))
            matches = [origin for origin, fixed in origins if holmes_io._same_json(params, fixed)]
            if matches and (facts := _log_page(params, reply)):
                for origin in matches:
                    yield origin, pos, ["logs"], [], facts
        except tool_coach._INVALID:
            continue


def collect(messages):
    """Map source issue numbers to later visible evidence before the pending assistant."""
    try:
        if not messages or messages[-1]["role"] != "assistant":
            return {}
        seen_action = False
        for msg in messages:
            if msg["role"] == "assistant":
                seen_action = True
            elif seen_action and msg["role"] != "tool":
                return {}
        arrivals = tool_coach._arrivals(messages, latest_only=False)
    except tool_coach._INVALID:
        return {}
    recovered = {}
    for pages in (_endpoints(messages, arrivals), _logs(arrivals)):
        for candidate in pages:
            _keep(recovered, *candidate)
    return recovered
