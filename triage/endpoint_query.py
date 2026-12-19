"""Static checks for a narrow set of Kubernetes discovery/v1 EndpointSlice projections.

No jq interpreter, replay of saved expressions or return of source text. Unknown
filters, rebindings and transformations cannot inherit a nearby field's scope.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from triage.query_review import _bound_queries, _comparison

_KEY = re.compile(r"[A-Za-z_][A-Za-z_0-9]*")
_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
_ENDPOINTS = re.compile(r"\[(?:\.endpoints\[\]\??|\(\.endpoints//\[\]\)\[\])\|(\{.*\})\]")
_IP = re.compile(r"\[\.endpoints\[\]\??\.addresses\[\]\??\.ip\]")
_ADDRESS = re.compile(r"\[\.endpoints\[\]\??\.addresses\[\]\??\]")
_ITEM = re.compile(r"\[(?:\.ports\[\])(\??)\|(.+)\]")
_METADATA = re.compile(r"\.metadata\.[A-Za-z_0-9]+|\.metadata\.labels\[@\]")
_PORT_GUARD = "if(.ports==null)then(null)else"
_PORT_FIELDS = {".port", ".protocol", ".name", ".appProtocol"}
_END_FIELDS = {
    ".conditions",
    ".conditions.ready",
    ".conditions.serving",
    ".conditions.terminating",
    ".targetRef.name",
    ".hostname",
    ".nodeName",
    ".zone",
    ".addresses",
    "[.addresses[]]",
    "[.addresses[]?]",
}


@dataclass
class _Shape:
    wrapped: bool
    fields: dict
    endpoint_key: str | None = None
    endpoint_fields: dict | None = None
    address_index: str | None = None
    port_key: str | None = None
    port_access: str | None = None
    slice_access: str | None = None
    slice_key: str | None = None
    slice_number: str | None = None
    slice_fields: dict | None = None
    address_key: str | None = None
    ready_addresses: bool = False
    length_key: str | None = None
    length_unit: str | None = None
    # Only a verified member projection can enable row-specific port fields.
    port_service: str | None = None
    service_key: str | None = None


def _require(test):
    if not test:
        raise ValueError("unsupported projection")


def _compact(expr):
    """Hide literals without interpreting predicates. Reject arbitrary jq interpolation."""

    def hide(m):
        value = m[0]
        if value == r'"\(.port)"':
            return "~"
        json.loads(value)
        return "@"

    _require(isinstance(expr, str) and 0 < len(expr) <= 4096 and not re.search(r"[@~]", expr))
    text = _LITERAL.sub(hide, expr)
    _require(re.fullmatch(r"[a-zA-Z0-9_@~.,:{}()|\[\]?=/ \t\r\n]+", text))
    _require(not re.search(r"[\w.]\s+\w|/\s+/|=\s+=", text))
    return re.sub(r"\s+", "", text)


def _fields(obj, *, shorthand=False):
    """Read one object constructor, including aliases, with no duplicate output keys."""
    _require(obj.startswith("{") and obj.endswith("}"))
    close = {"{": "}", "[": "]", "(": ")"}
    stack, result, start = [], {}, 1
    for pos, c in enumerate(obj[1:-1] + ",", 1):
        if c in close:
            stack.append(close[c])
            _require(len(stack) <= 10)
        elif c in "]})":
            _require(stack and stack.pop() == c)
        elif c == "," and not stack:
            key, sep, value = obj[start:pos].partition(":")
            _require(_KEY.fullmatch(key) and key not in result and (sep or shorthand))
            result[key] = value if sep else "." + key
            start = pos + 1
    _require(not stack and result)
    return result


def _port_query(value):
    """Return accessor mode and any reliably projected per-port number key."""
    if value == ".ports":
        return "plain", "port", None
    item = _ITEM.fullmatch(value)
    _require(item)
    view = item[2]
    # "." denotes a number projected directly, distinct from an object key or a formatted string.
    fields = None
    number = "." if view == ".port" else None
    if view not in {".port", "~"}:
        fields = _fields(view, shorthand=True)
        _require(set(fields.values()) <= _PORT_FIELDS)
        number = next((key for key, field in fields.items() if field == ".port"), None)
    return ("optional" if item[1] else "required"), number, fields


def _nested(shape, obj, *, target_list=False):
    fields = shape.endpoint_fields = _fields(obj, shorthand=True)
    for key, value in fields.items():
        if value in _END_FIELDS or (target_list and value == "[.targetRef.name]"):
            continue
        if value in ("[.addresses[].ip]", "[.addresses[]?.ip]"):
            _require(not shape.address_index)
            shape.address_index = "nested"
        else:
            _require(not shape.port_key)
            shape.port_access, _, _ = _port_query(value)
            shape.port_key = key


def _projection(expr, *, include_lengths=False, target_list=False):
    text = _compact(expr)
    wrapped = text.startswith("[")
    if wrapped:
        _require(text.endswith("]"))
        text = text[1:-1]
    prefix = re.match(r"^\.items(?:\[\]|\|\.\[\])\|", text)
    _require(prefix)
    body = text[prefix.end() :]
    if body.startswith("select("):
        condition, end, body = body[7:].partition(")|{")
        _require(end)
        _require(
            condition == ".metadata.labels[@]|test(@)"
            or all(part in {".metadata.name==@", ".metadata.labels[@]==@"} for part in condition.split("or"))
        )
        body = "{" + body
    shape = _Shape(wrapped, _fields(body, shorthand=True))
    for key, value in shape.fields.items():
        if value == ".spec" or _METADATA.fullmatch(value):
            continue
        if include_lengths and value in ("(.endpoints|tostring|length)", "(.endpoints|length)"):
            _require(not shape.length_key)
            shape.length_key = key
            shape.length_unit = "characters" if "tostring" in value else "length"
        elif _IP.fullmatch(value):
            _require(not shape.address_index)
            shape.address_index = "direct"
        elif _ADDRESS.fullmatch(value):
            _require(not shape.address_key)
            shape.address_key = key
            shape.ready_addresses = key == "ready"
        elif re.fullmatch(r"\[\.endpoints\[\]\??\.conditions\.ready\]", value):
            continue
        elif match := _ENDPOINTS.fullmatch(value):
            _require(not shape.endpoint_key)
            shape.endpoint_key = key
            _nested(shape, match[1], target_list=target_list)
        else:
            _require(not shape.slice_key)
            guarded = value.startswith(_PORT_GUARD) and value.endswith("end")
            source = value[len(_PORT_GUARD) : -3] if guarded else value
            shape.slice_access, shape.slice_number, shape.slice_fields = _port_query(source)
            if guarded:
                # Only this slice-level guard and a required traversal.
                # Missing arrays remain null instead of silently becoming [].
                _require(shape.slice_access == "required")
                shape.slice_access = "guarded"
            shape.slice_key = key
    return shape


def _rows(shape, data, *, expr=None):
    rows = data["results"]
    if shape.wrapped:
        _require(len(rows) == 1 and isinstance(rows[0], list))
        rows = rows[0]
    return _validate_rows(shape, data, rows, expr)


def _slice_rows(shape, data, *, expr=None, allow_empty=False):
    """Read all arrays from a single verified EndpointSlice response.

    The pinned jq runner emits one outer array per page. Apply scope and
    uniqueness checks to their union. The wire match count still refers to
    the original arrays. Never combine separate calls or rewrite this data.
    """
    pages = data["results"]
    total = data["total_items_processed"]
    # Empty API pages do not run jq, even for an array constructor. A
    # processed page with no selected rows emits [] *inside* results.
    if not pages and allow_empty and not total:
        return []
    if shape.wrapped:
        _require(pages and all(type(page) is list for page in pages))
        _require(sum(map(len, pages)) <= total)
        visible = [row for page in pages for row in page]
        if len(pages) > 1 and expr is not None and "select(" not in _compact(expr).partition("{")[0]:
            # An unfiltered projection emits one row per slice.
            _require(len(visible) == total)
    else:
        visible = pages
    if not visible and allow_empty:
        from triage import endpoint_scope

        _require(expr is not None and "select(" in _compact(expr).partition("{")[0])
        endpoint_scope.projected(expr, data, shape, [])
        return []
    return _validate_rows(shape, data, visible, expr)


def _validate_rows(shape, data, rows, expr):
    """Check all visible rows of one response against the same projection and API scope."""
    _require(rows and len(rows) <= data["total_items_processed"])
    if shape.port_service is None:
        _require(all(isinstance(r, dict) and r.keys() == shape.fields.keys() for r in rows))
    else:
        required = shape.fields.keys() - {shape.slice_key}
        for row in rows:
            _require(isinstance(row, dict) and isinstance(row.get(shape.service_key), str))
            expected = shape.fields.keys() if row[shape.service_key] == shape.port_service else required
            _require(row.keys() == expected)
    if expr is not None:
        from triage import endpoint_scope

        endpoint_scope.projected(expr, data, shape, rows)
    return rows


def _addresses(rows, key):
    addresses = [r[key] for r in rows]
    _require(all(isinstance(items, list) for items in addresses))
    _require(all(isinstance(a, str) and a.strip() for items in addresses for a in items))
    count = sum(map(len, addresses))
    _require(count)
    return count


def _has_numbers(shape, row):
    if not shape.slice_number:
        return False
    if shape.port_service is not None and row[shape.service_key] != shape.port_service:
        return False
    ports = row[shape.slice_key]
    if not isinstance(ports, list) or not ports:
        return False
    if shape.slice_number != ".":
        if not all(isinstance(p, dict) for p in ports):
            return False
        if shape.slice_fields:
            for port in ports:
                if port.keys() != shape.slice_fields.keys():
                    return False
                seen = {}
                for key, source in shape.slice_fields.items():
                    value = port[key]
                    if source == ".port":
                        if type(value) is not int:
                            return False
                    elif value is not None and not isinstance(value, str):
                        return False
                    if seen.setdefault(source, value) != value:
                        return False
        ports = [p.get(shape.slice_number) for p in ports]
    return all(type(n) is int and 1 <= n <= 65535 for n in ports)


def _empty_ports(shape, rows):
    """Count only objects with exactly the requested keys and expected missing-field behavior."""
    _require(shape.port_access in ("plain", "optional"))
    missing = linked = 0
    for row in rows:
        endpoints = row[shape.endpoint_key]
        _require(isinstance(endpoints, list))
        for endpoint in endpoints:
            _require(isinstance(endpoint, dict) and endpoint.keys() == shape.endpoint_fields.keys())
            value = endpoint[shape.port_key]
            _require(value is None if shape.port_access == "plain" else value == [])
        missing += len(endpoints)
        if endpoints and _has_numbers(shape, row):
            linked += 1
    _require(missing)
    return {"endpoint_rows": missing, "slices_with_ports": linked}


def _possible_iterators(shape):
    """Given the tool's top-level items array, locate unguarded traversals below each slice."""
    choices = []
    for key in ("endpoints", "addresses"):
        if any(re.search(r"\." + key + r"\[\](?!\?)", v) for v in shape.fields.values()):
            choices.append(key)
    if shape.port_access == "required":
        choices.append("nested_ports")
    if shape.slice_access == "required":
        choices.append("slice_ports")
    return choices


def _check_totals(shape, data, category, expr):
    """Pinned Holmes counts only completed pages before an error, all pages on success."""
    from triage import endpoint_scope

    total = data.get("total_items_processed")
    _require(type(total) is int and total >= 0)
    if not total:
        return
    if category in ("jq_index", "jq_iterate"):
        # A failing page must contain at least one more object. In a namespace a
        # field selector for a single name cannot match it and an earlier page.
        if data["scope"]["namespace"]:
            endpoint_scope._fields(data["scope"], total + 1)
    elif category == "empty":
        # A wrapped expression would emit at least one array. An unfiltered
        # projection would emit one object per input, even without endpoints.
        _require(not shape.wrapped and expr is not None and "select(" in _compact(expr).partition("{")[0])
        endpoint_scope.projected(expr, data, shape, [])


def _check(shape, data, category, *, expr=None):
    if (shape.address_index and category in ("jq_index", "empty")) or (
        shape.port_access == "required" and category == "jq_iterate"
    ):
        _check_totals(shape, data, category, expr)
    if category == "jq_index" and shape.address_index:
        _require(
            re.fullmatch(
                r'jq expression failed[.:] jq: error \(at <stdin>:[0-9]+\): Cannot index string with string "ip"\s*',
                data["stderr"],
            )
        )
        return {
            "issue": "address_index",
            "access": shape.address_index,
            "also_reads_nested_ports": bool(shape.port_key),
        }
    if category == "jq_iterate" and shape.port_access == "required":
        _require(
            not shape.address_index
            and shape.slice_access != "required"
            and re.fullmatch(
                r"jq expression failed[.:] jq: error \(at <stdin>:[0-9]+\): Cannot iterate over null \(null\)\s*",
                data["stderr"],
            )
        )
        sources = _possible_iterators(shape)
        return {"issue": "port_iteration", "possible_sources": sources}
    if category == "empty" and shape.address_index:
        return {"issue": "untested_address"}
    if category != "nonempty" or shape.address_index:
        return None
    rows = _slice_rows(shape, data, expr=expr)
    _require(not (shape.address_key and shape.endpoint_key))
    details = {}
    if shape.ready_addresses:
        details["addresses_named_ready"] = _addresses(rows, "ready")
    if shape.port_key:
        return {
            "issue": "port_missing",
            "access": shape.port_access,
            **_empty_ports(shape, rows),
            **details,
        }
    return {"issue": "ready_label", **details} if details else None


def _paired_removal(item, payload, observations):
    """Record an exact three-character deletion only after a verified later reply."""
    params, data = payload
    candidates = [(row, (q, body["scope"])) for row, (q, body) in observations]
    match = _comparison(item, (params, data["scope"]), candidates)
    original = params["jq_expr"]
    if not match or original.count(".ip") != 1:
        return None
    later, body = next(pair for row, pair in observations if row["call"] == match["call"])
    if original.replace(".ip", "") != later["jq_expr"]:
        return None
    try:
        shape = _projection(later["jq_expr"])
        if shape.address_key is not None and shape.endpoint_key is None:
            # A second projection of the same endpoints would need an independent consistency check.
            _check(shape, body, "nonempty", expr=later["jq_expr"])
            count = _addresses(_slice_rows(shape, body, expr=later["jq_expr"]), shape.address_key)
            return {"call": match["call"], "visible_from": match["visible_from"], "addresses": count}
    except ValueError:
        pass
    return None


def assess(raw, trace):
    """Public rows identify verified discovery/v1 queries without exposing requests or replies."""
    observations = [
        (row, pair)
        for row, pair in _bound_queries(raw, trace)
        if pair
        and row["kind"] == "jq"
        and pair[0]["kind"].lower() == "endpointslices"
        and pair[1]["scope"]["api_version"] == "discovery.k8s.io/v1"
    ]
    rows = []
    for item, payload in observations:
        params, data = payload
        row = {k: item[k] for k in ("call", "turn", "visible_from", "category")}
        try:
            shape = _projection(params["jq_expr"])
            issue = _check(shape, data, item["category"], expr=params["jq_expr"])
        except ValueError:
            row["review"] = "unsupported"
        else:
            if issue:
                row.update(review="check", **issue)
                if issue.get("access") == "direct" and (later := _paired_removal(item, payload, observations)):
                    row["later"] = later
            else:
                row["review"] = "no_finding"
        rows.append(row)
    return rows


def inspect(raw, trace):
    findings = [r for r in assess(raw, trace) if r["review"] == "check"]
    if findings:
        return {"version": 1, "findings": sorted(findings, key=lambda r: (r["visible_from"], r["call"]))}
    return None


def explain(row):
    issue = row["issue"]
    text = []
    if issue == "untested_address":
        text.append("返回列表为空，未报告地址错误。表达式仍对地址字符串取 .ip，不能确认走到了这一步。")
    if issue == "address_index":
        text.append("回包提示对字符串取 ip。EndpointSlice 的地址元素已经是字符串，去掉地址后的 .ip。")
        if row["also_reads_nested_ports"]:
            text.append("同一表达式还在端点下读端口。只修地址仍可能拿不到端口。")
    if issue == "port_iteration":
        if row.get("possible_sources") == ["nested_ports"]:
            text.append("回包提示遍历空值。按工具输入约定，只有端点内的 .ports[] 可能触发。")
        else:
            text.append("回包提示遍历空值，无法唯一确定触发位置。")
            if sources := row.get("possible_sources"):
                labels = {"endpoints": "端点列表", "addresses": "地址列表", "nested_ports": "端点内的端口列表"}
                text.append("需分别核对" + "、".join(labels[field] for field in sources) + "。")
        text.append("端口应从所属切片读取。")
    if issue == "port_missing":
        value = "空数组" if row["access"] == "optional" else "null"
        text.append(f"查询有返回，但在端点下取端口，{row['endpoint_rows']} 个端点记录的该字段都是{value}。")
        if n := row["slices_with_ports"]:
            text.append(f"同一回包至少有 {n} 个对应切片列出了端口号，可直接核对。")
        else:
            text.append("应从所属切片读取端口。当前空值不能证明服务没有端口。")
    if count := row.get("addresses_named_ready"):
        text.append(
            f"名为 ready 的列表共收集 {count} 个地址，没有按就绪条件筛选。请单独核对每个端点的 .conditions.ready。"
        )
    return "".join(text)


def markdown(view):
    lines = ["## EndpointSlice 地址、端口与就绪条件", ""]
    for row in view["findings"]:
        lines.append(
            f"- 调用 #{row['call']} 在第 {row['turn']} 轮发出，第 {row['visible_from']} 轮可见。{explain(row)}"
        )
        if later := row.get("later"):
            lines.append(
                f"  后续调用 #{later['call']} 的表达式仅删除了 .ip，第 {later['visible_from']} 轮看到 "
                f"{later['addresses']} 个地址。两次查询时资源状态可能不同。"
            )
    return "\n".join(lines)
