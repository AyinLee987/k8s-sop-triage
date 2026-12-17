"""Review-only checks on one issued query. Never look at history, tool output or a draft."""

from __future__ import annotations

from triage import endpoint_retry, jq_fallback, query_review, table_columns

ADVICE = {
    "jq_fallback": (
        "请核对 jq 版本。对象字段值直接用 // 时，部分版本可能编译失败。"
        "可给整个默认值表达式加括号。若要区分 false、null 和缺失值，需先核实取值意图。"
    ),
    "address_index": "按 EndpointSlice 的地址类型，列表元素是字符串。若取到元素，继续读取 ip 属性会出错。请核对地址取值方式。",
    "literal_field_selector": "字段选择器收到的是字符串 null。请核对是否原本希望省略筛选，或应提供完整的字段条件。",
    "service_columns": "请核对 Service 的端口和选择器两列。路径被放进了数组下标，可能无法打印。",
    "service_label": "请核对 EndpointSlice 服务标签列的键名写法。标签键中的点需要转义。",
}


def risk(request, issued, turn):
    """The API version and the presence of matching objects are unknown at issue time."""
    fn = request["function"]
    kind = query_review.TOOLS.get(fn["name"])
    if not kind:
        return None
    params = query_review._object(fn["arguments"])
    if kind == "jq":
        params = endpoint_retry._issue_params(params)
    if not query_review._valid_query(kind, params) or params["namespace"] != "boutique":
        return None
    if params["field_selector"] == "null":
        return "literal_field_selector"
    if kind == "jq":
        entry = endpoint_retry._request(request, issued, turn)
        if entry and entry.shape and entry.shape.address_index:
            return "address_index"
        if jq_fallback.grouped(params["jq_expr"]) is not None:
            return "jq_fallback"
    elif params["kind"] in ("services", "endpointslices"):
        match = table_columns._columns(params)
        if match:
            return match[0]
    return None
