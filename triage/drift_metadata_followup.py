"""Report only newly observed metadata attempts and first comparable values."""

from __future__ import annotations

from triage import (
    decision_columns,
    decision_drift,
    drift_prompt,
    metadata_receipt,
    query_review,
    tool_coach,
    tool_retry_context,
)


def _origin(pos, req, reply):
    if metadata_receipt.issue(pos, req) != "metadata_path":
        return None
    args = decision_columns.table_args(req)
    namespace = args.get("namespace")
    if not decision_drift._namespace(namespace) or namespace == "null":
        return None
    if tool_retry_context._response(req, reply, req["function"]["name"], args) in ("empty", "nonempty"):
        return args
    return None


def _attempt(pos, req, reply):
    fn = req["function"]
    if query_review.TOOLS.get(fn["name"]) != "jq":
        return None
    args = query_review._object(fn["arguments"])
    if not args or not query_review._valid_query("jq", dict.fromkeys(query_review._FIELDS["jq"]) | args):
        return None
    if args["kind"] not in ("replicasets", "endpointslices"):
        return None
    state = tool_retry_context._response(req, reply, fn["name"], args)
    shape = metadata_receipt.projection(args)
    page = {**pos, "state": state, "projection": shape["target"]}
    if "selected" in shape:
        page["selected"] = shape["selected"]
    return args, page, metadata_receipt.values(args, reply, fn["name"], state)


def _latest(origin, source, attempts, turn):
    first_attempt = first_value = None
    for args, page, values in attempts:
        if page["turn"] < origin["visible_from"] or any(
            args.get(k) != source[k] for k in ("kind", "namespace")
        ):
            continue
        changed = [k for k in ("field_selector", "label_selector") if args.get(k) != source.get(k)]
        first_attempt = first_attempt or page["turn"]
        has_value = bool(not changed and values and values["nonblank"])
        if has_value:
            first_value = first_value or page["turn"]
        if page["turn"] != turn or (first_attempt != turn and not (has_value and first_value == turn)):
            continue
        yield {
            **page,
            "prior_turn": origin["turn"],
            "prior_issued": origin["issued"],
            "resource": source["kind"],
            "original_filter": bool(source.get("filter_pattern")),
            "changed_selectors": changed,
            "first_attempt": first_attempt == turn,
            "first_value": has_value and first_value == turn,
            **({"values": values} if not changed and values else {}),
        }


def latest(history, first):
    """Read a complete prefix, never a model response beyond this batch."""
    turn, _ = drift_prompt._checked_history(history)
    result = {"through_turn": turn, "pages": []}
    targets = {(v["turn"], v["issued"]) for v in first if v["kind"] == "metadata_path" and v["turn"] < turn}
    if not targets or not any(
        query_review.TOOLS.get(req["function"]["name"]) == "jq" for _, req, _ in tool_coach._arrivals(history)
    ):
        return result
    origins, attempts = [], []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if (pos["turn"], pos["issued"]) in targets:
            if source := _origin(pos, req, reply):
                origins.append((pos, source))
        elif origins and (candidate := _attempt(pos, req, reply)):
            attempts.append(candidate)
    result["pages"] = sorted(
        (p for origin, source in origins for p in _latest(origin, source, attempts, turn)),
        key=lambda p: (p["issued"], p["prior_issued"]),
    )
    return result
