"""Review-only checks on one issued query. Never look at history, tool output or a draft."""

from __future__ import annotations

from triage import endpoint_retry, query_review, table_columns

ADVICE = {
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
    if not query_review._valid_query(kind, params) or params["namespace"] != "boutique":
        return None
    if params["field_selector"] == "null":
        return "literal_field_selector"
    if kind == "jq":
        entry = endpoint_retry._request(request, issued, turn)
        if entry and entry.shape and entry.shape.address_index:
            return "address_index"
    elif params["kind"] in ("services", "endpointslices"):
        match = table_columns._columns(params)
        if match:
            return match[0]
    return None
