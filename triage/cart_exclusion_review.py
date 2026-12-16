"""Verify request risks, visible exclusions and archived pages for local review."""

from __future__ import annotations

from collections import Counter

from triage import (
    cart_exclusion,
    log_control,
    log_pages,
    log_stages,
    turn_replay,
)


def audit(raw, trace, *, include_retry=False):
    projection = turn_replay.project(raw, trace)
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, allow_abstain=True, conflicts=conflicts)
    if not events or not projection.get("available"):
        return None
    hits = {}
    states = Counter()
    for event in events:
        if event["tool"] != "fetch_pod_logs":
            continue
        i = event["call"]
        params = args.get(i)
        if log_stages._scope(params) != "frontend" or not log_control._identified(
            "boutique", params["pod_name"], "frontend"
        ):
            continue
        if not params["exclude_filter"]:
            states["no_exclusion"] += 1
        elif not cart_exclusion._terms(params):
            states["unsupported"] += 1
        elif risk := cart_exclusion.inspect(params):
            states["risk"] += 1
            hits[i] = {**{key: event[key] for key in ("call", "turn", "visible_from")}, **risk}
        else:
            states["no_error_prefix_overlap"] += 1
    for event, body, footer, _ in log_pages.validated_pages(raw, events, args, ("frontend",)):
        i = event["call"]
        if (
            i not in hits
            or i in conflicts
            or projection["events"][i - 1]["response"] != "verified"
            or not log_pages.archived_output(raw["tool_calls"][i - 1], body, footer, args[i])
        ):
            continue
        if observed := cart_exclusion.reply(args[i], body + footer):
            hits[i]["reply"] = observed
            if include_retry and projection["events"][i - 1].get("cart_reply"):
                from triage import cart_exclusion_retry

                if plan := cart_exclusion_retry.plan(args[i], body + footer):
                    hits[i]["retry"] = plan
    return states, list(hits.values())
