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
        at = page["turn"]
        if turn is not None and at != turn:
            continue
        if first_attempt != at and not (has_value and first_value == at):
            continue
        yield {
            **page,
            "prior_turn": origin["turn"],
            "prior_issued": origin["issued"],
            "resource": source["kind"],
            "original_filter": bool(source.get("filter_pattern")),
            "changed_selectors": changed,
            "first_attempt": first_attempt == at,
            "first_value": has_value and first_value == at,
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
    result["pages"] = _trace(history, targets, turn)
    return result


def trace(history, first):
    """All tied milestones for a complete, checked history in one pass over the arrivals."""
    targets = {(v["turn"], v["issued"]) for v in first if v["kind"] == "metadata_path"}
    return _trace(history, targets, None) if targets else []


def _trace(history, targets, turn):
    origins, attempts = [], []
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if (pos["turn"], pos["issued"]) in targets:
            if source := _origin(pos, req, reply):
                origins.append((pos, source))
        elif origins and (candidate := _attempt(pos, req, reply)):
            attempts.append(candidate)
    return sorted(
        (p for origin, source in origins for p in _latest(origin, source, attempts, turn)),
        key=lambda p: (p["issued"], p["prior_issued"]),
    )


# A second Kubernetes query may already be reading the requested field,
# including via an alias or table. Allow only explicitly unrelated kinds.
_OTHER_RESOURCES = frozenset(
    {
        "pods",
        "services",
        "events",
        "deployments",
        "endpointslices",
        "endpoints",
        "statefulsets",
        "daemonsets",
        "nodes",
        "jobs",
        "configmaps",
        "namespaces",
    }
)


def _narrow_source(req):
    # A second column can expose the entire annotation map or the
    # correctly escaped key. Don't infer anything from mixed attempts.
    args = decision_columns.table_args(req)
    if not args or args.get("field_selector"):
        return False
    paths = [part.partition(":")[2] for part in args["columns"].split(",")]
    relevant = [s for s in paths if s == ".metadata" or ".metadata.annotations" in s]
    return relevant == [".metadata.annotations.deployment.kubernetes.io/revision"]


def _only_pair(arrivals, page):
    prior = page["prior_issued"]
    current = page["issued"]
    target = None
    for pos, req, reply in arrivals:
        if pos["issued"] == prior:
            if not _narrow_source(req):
                return False
            continue
        if pos["turn"] < page["prior_turn"]:
            continue
        fn = req["function"]
        if fn["name"] not in query_review.TOOLS:
            continue
        args = query_review._object(fn["arguments"])
        if pos["issued"] != current:
            if not args or args.get("kind") not in _OTHER_RESOURCES:
                return False
            continue
        target = args, reply, fn["name"]
    return bool(target and metadata_receipt.other_revision_rows(*target))


def note(page):
    """Only fixed fields and verified issue numbers, never returned values."""
    text = (
        f"发出 #{page['issued']} 的 jq 有结果，但未选取 #{page['prior_issued']} 所查的 ReplicaSet 自身的发布序号注解"
        ' .metadata.annotations["deployment.kubernetes.io/revision"]。'
    )
    if page["changed_selectors"]:
        text += "两次请求的选择器参数不同。"
    if page["selected"]:
        text += "本次 jq 另按名称筛选。"
    if page["original_filter"]:
        text += "原表有整行筛选。"
    return text + "若仍需该字段，请先核对对象范围和其他回包。"


def revision_notes(history, first):
    """Return at most one guarded reminder about a specific later query."""
    sources = [v for v in first if v["kind"] == "metadata_path"]
    if len(sources) != 1:
        return {}
    pages = latest(history, sources)["pages"]
    if len(pages) != 1:
        return {}
    p = pages[0]
    if (
        p["resource"] != "replicasets"
        or not p["first_attempt"]
        or p["state"] != "nonempty"
        or p["projection"] != "not_projected"
        or "field_selector" in p["changed_selectors"]
    ):
        return {}
    if not _only_pair(tool_coach._arrivals(history, latest_only=False), p):
        return {}
    return {p["issued"]: note(p)}
