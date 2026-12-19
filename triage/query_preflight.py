"""Review-only checks on one issued query. Never look at history, tool output or a draft."""

from __future__ import annotations

from triage import (
    endpoint_query,
    endpoint_retry,
    endpoint_scope,
    jq_fallback,
    metadata_projection,
    query_review,
    table_columns,
)

ADVICE = {
    "replicaset_name_conflict": metadata_projection.NAME_CONFLICT,
    "jq_fallback": (
        "请核对 jq 版本。对象字段值直接用 // 时，部分版本可能编译失败。"
        "可给整个默认值表达式加括号。若要区分 false、null 和缺失值，需先核实取值意图。"
    ),
    "address_index": "按 EndpointSlice 的地址类型，列表元素是字符串。若取到元素，继续读取 ip 属性会出错。请核对地址取值方式。",
    "selector_conflict": (
        "API 条件和表达式筛选不能同时命中同一切片。请核对服务标签、对象名和目标范围。"
        "即使查询返回空列表，也不能据此认定服务没有后端。"
    ),
    "literal_field_selector": "字段选择器收到的是字符串 null。请核对是否原本希望省略筛选，或应提供完整的字段条件。",
    "service_columns": "请核对 Service 的端口和选择器两列。路径被放进了数组下标，可能无法打印。",
    "service_label": table_columns.LABEL_ADVICE,
}


def risk(request, issued, turn):
    """The API version and the presence of matching objects are unknown at issue time."""
    fn = request["function"]
    kind = query_review.TOOLS.get(fn["name"])
    if not kind:
        return None
    params = query_review._object(fn["arguments"])
    if kind == "jq":
        if metadata_projection.name_conflict(params):
            return "replicaset_name_conflict"
        params = endpoint_retry._issue_params(params)
        if (
            params
            and params.get("namespace") == "boutique"
            and isinstance(params.get("kind"), str)
            and params["kind"].lower() == "services"
        ):
            # Issue-time risk only. The actual echo and scope still have to
            # confirm any omitted selectors once a reply is available.
            params = {"field_selector": None, "label_selector": None, **params}
    if not query_review._valid_query(kind, params) or params["namespace"] != "boutique":
        return None
    if params["field_selector"] == "null":
        return "literal_field_selector"
    if kind == "jq":
        entry = endpoint_retry._request(request, issued, turn)
        if entry and entry.shape:
            if (
                entry.selection
                and (params["label_selector"] or params["field_selector"])
                and endpoint_scope.pending_issue(params, entry.shape) == "selector_conflict"
            ):
                return "selector_conflict"
            if entry.shape.address_index:
                return "address_index"
        if jq_fallback.grouped(params["jq_expr"]) is not None:
            return "jq_fallback"
    elif params["kind"] in ("services", "endpointslices"):
        match = table_columns._columns(params)
        if match:
            return match[0]
    return None


ADDRESS_STATES = (
    "输出名 ready 不能证明地址所属端点已经就绪。"
    "请在每个端点内一起返回地址数组和就绪标记，按明确为真的标记核对。"
    "分开的两个列表无法确认每个地址属于哪个端点。"
)


MEMBER_STATES = (
    "输出名 ready 不代表成员已按就绪状态筛选。请用同一成员里的就绪标记核对地址，"
    "只把明确为真的成员计入就绪数，单独保留未知状态。"
)


def ready_address(request, issued, turn):
    """Match the source path of a ready alias, never literal text or an actual readiness flag."""
    entry = endpoint_retry._request(request, issued, turn)
    if not entry or not entry.shape or entry.params["namespace"] != "boutique":
        return None
    shape = entry.shape
    for key, path in shape.fields.items():
        if key.lower() == "ready" and (
            endpoint_query._IP.fullmatch(path) or endpoint_query._ADDRESS.fullmatch(path)
        ):
            return ADDRESS_STATES
    fields = shape.endpoint_fields or {}
    for key, path in fields.items():
        if key.lower() != "ready" and shape.endpoint_key.lower() != "ready":
            continue
        if path in endpoint_retry._ADDRESS or path in ("[.addresses[].ip]", "[.addresses[]?.ip]"):
            if any(v in (".conditions", ".conditions.ready") for v in fields.values()):
                return MEMBER_STATES
            return ADDRESS_STATES
    return None
