"""Prepare a local EndpointSlice projection edit. Never execute a query or emit a saved expression."""

from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field

from triage import endpoint_query as schema
from triage import endpoint_scope
from triage.query_review import _bound_queries

_ADDRESS = re.compile(r"\.addresses\s*\[\s*\]\s*\??\s*(?P<suffix>\.ip)\b")
_BINDING = ". as $slice | "


def _member(mask, start, key):
    """Return the value bounds in an already checked object. Literals are length-preserving masks."""
    level = 0
    left = start + 1
    for offset in range(left, len(mask)):
        char = mask[offset]
        if not level and char in ",}":
            field = mask[left:offset]
            name, colon, _ = field.partition(":")
            if name.strip() == key:
                anchor = left + len(name) + 1 if colon else left
                lo = anchor + len(mask[anchor:offset]) - len(mask[anchor:offset].lstrip())
                hi = left + len(field.rstrip())
                return lo, hi, not colon
            if char == "}":
                break
            left = offset + 1
        elif char in "[({":
            level += 1
        elif char in "])}":
            level -= 1
    raise ValueError("unknown member")


def _port_edits(shape, expr, mask):
    outer = mask.index("{")
    start, end, _ = _member(mask, outer, shape.endpoint_key)
    inner = mask.index("{", start, end)
    lo, hi, shorthand = _member(mask, inner, shape.port_key)
    original = expr[lo:hi]
    if shorthand:
        if original != "ports":
            raise ValueError("unexpected shorthand")
        replacement = "ports: $slice.ports"
    else:
        if schema._compact(original) != shape.endpoint_fields[shape.port_key]:
            raise ValueError("ambiguous projection")
        at = mask.index(".ports", lo, hi) - lo
        replacement = original[:at] + "$slice" + original[at:]
        if shape.port_access != "plain":
            # Iterating with ? would silently turn an absent port list into an empty list.
            replacement = "if $slice.ports == null then null else " + replacement + " end"
    return [(outer, outer, _BINDING), (lo, hi, replacement)]


def _rewrite(expr: str) -> str | None:
    """Edit only recognized field accesses. Caller must separately prove API, reply and eligibility."""
    try:
        shape = schema._projection(expr)
        mask = schema._LITERAL.sub(lambda m: "X" * len(m[0]), expr)
        edits = []
        if shape.address_index:
            matches = list(_ADDRESS.finditer(mask))
            if len(matches) != 1:
                return None
            edits.append((*matches[0].span("suffix"), ""))
        if shape.port_key:
            edits.extend(_port_edits(shape, expr, mask))
        if not edits:
            return None
        boundary = len(expr)
        for start, stop, replacement in sorted(edits, reverse=True):
            if stop > boundary or start < 0 or stop < start:
                return None
            expr = expr[:start] + replacement + expr[stop:]
            boundary = start
        return expr if len(expr) <= 4096 else None
    except ValueError:
        return None


@dataclass(frozen=True)
class Proposal:
    """Only summary may leave the local process. Private fields are not observations."""

    summary: dict
    params: dict | None = field(default=None, repr=False)
    reconstructed: list | None = field(default=None, repr=False)
    scope_unverified: bool = field(default=False, repr=False)


def _reuse(shape, data):
    """Rebuild a numeric port projection from its own parent, without joining by position across slices."""
    if shape.port_access != "optional" or shape.endpoint_fields[shape.port_key] != "[.ports[]?|.port]":
        return None
    # Work only on the private copy. _slice_rows returns references to its
    # rows, preserving every array boundary and the position of each member.
    updated = deepcopy(data["results"])
    rows = schema._slice_rows(shape, {**data, "results": updated})
    active = [row for row in rows if row[shape.endpoint_key]]
    if not active or not all(schema._has_numbers(shape, row) for row in active):
        return None
    for row in active:
        projected = row[shape.slice_key]
        ports = projected if shape.slice_number == "." else [p[shape.slice_number] for p in projected]
        for endpoint in row[shape.endpoint_key]:
            endpoint[shape.port_key] = list(ports)
    return updated


def _candidate(row, params, data):
    """One step only. No later queries, final text or grades enter any edit decision."""
    if (
        row["kind"] != "jq"
        or params["kind"].lower() != "endpointslices"
        or data["scope"]["api_version"] != "discovery.k8s.io/v1"
    ):
        return None
    try:
        expr = params["jq_expr"]
        shape = schema._projection(expr)
        issue = schema._check(shape, data, row["category"], expr=expr)
    except ValueError:
        return None
    if not issue:
        return None
    summary = {k: row[k] for k in ("call", "turn", "visible_from")}
    summary["issue"] = issue["issue"]
    if row["category"] in ("jq_index", "jq_iterate") and endpoint_scope.pending_issue(
        params, shape, require_known=True
    ):
        return Proposal({**summary, "action": "hold"}, scope_unverified=True)
    if issue["issue"] == "untested_address":
        return Proposal({**summary, "action": "hold"})
    if issue["issue"] == "ready_label":
        return Proposal({**summary, "action": "clarify_ready"})
    if issue["issue"] == "port_missing" and issue["slices_with_ports"]:
        reused = _reuse(shape, data)
        if reused is not None:
            return Proposal(
                {
                    **summary,
                    "action": "reuse",
                    "endpoint_rows": issue["endpoint_rows"],
                    "slice_rows": issue["slices_with_ports"],
                    "review_ready": shape.ready_addresses,
                },
                reconstructed=reused,
            )
    revised = _rewrite(expr)
    if revised is None:
        return Proposal({**summary, "action": "hold"})
    edits = []
    if shape.address_index:
        edits.append("drop_ip")
    if shape.port_key:
        edits.append("slice_ports")
        if shape.port_access != "plain":
            edits.append("preserve_missing")
    ready = shape.ready_addresses or (
        shape.address_index == "direct" and schema._IP.fullmatch(shape.fields.get("ready", "")) is not None
    )
    return Proposal(
        {**summary, "action": "draft", "edits": edits, "review_ready": ready},
        params={**params, "jq_expr": revised},
    )


def proposals(raw, trace):
    """Return local previews. Never serialize Proposal objects, execute them or alter the source."""
    for row, pair in _bound_queries(raw, trace):
        if pair and (candidate := _candidate(row, *pair)):
            yield candidate


def inspect(raw, trace):
    rows = [p.summary for p in proposals(raw, trace)]
    if rows:
        return {"version": 1, "proposals": sorted(rows, key=lambda r: (r["visible_from"], r["call"]))}
    return None


def describe(item):
    action = item["action"]
    if action == "hold":
        return "暂不改写。先确认实际命中的对象和返回结构。"
    if action == "clarify_ready":
        return "保留地址列表，单独核对 .conditions.ready。不能从字段名称推断筛选条件。"
    if action == "reuse":
        text = f"若需端点适用的端口，按各自所属的 {item['slice_rows']} 个切片，在副本中重建 {item['endpoint_rows']} 条端点记录的端口号列表，不发起补查。"
    else:
        edits = item["edits"]
        text = "候选查询保留原范围和别名。"
        if "drop_ip" in edits:
            text += "删除地址字符串后的 .ip。"
        if "slice_ports" in edits:
            text += "若要查看端点适用的端口，先绑定当前切片，再从该切片读取端口。"
        if "preserve_missing" in edits:
            text += "缺失端口保留 null，显式空列表保留 []。"
    if item["review_ready"]:
        text += "仍需核对 ready 的含义，改稿没有添加就绪筛选。"
    return text


def markdown(view):
    lines = ["## 候选动作", ""]
    for row in view["proposals"]:
        lines.append(f"- 调用 #{row['call']} 在第 {row['visible_from']} 轮可见。{describe(row)}")
    return "\n".join(lines)
