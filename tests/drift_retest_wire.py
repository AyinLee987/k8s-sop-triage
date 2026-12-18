"""Six synthetic Holmes histories. No cluster or saved conversations are used."""

import json

from test_endpoint_query import BAD_IP, VERSION
from test_log_arguments import ERR, FIXED
from test_log_arguments import broken as broken_log
from test_query_arguments import _params
from test_query_arguments import broken as broken_query
from test_query_comparison import DENIED, KIND
from test_query_visibility import TOOLS, _query

_LOG = "fetch_pod_logs"
_SCOPE = "kubernetes.io/service-name=parcel"
_DIRECT = ".items[] | {hosts: [.endpoints[]?.addresses[]?.ip]}"
_NESTED = ".items[] | {members: [.endpoints[]? | {hosts: [.addresses[]?.ip]}]}"


def _history(*turns):
    """Give each issued call one linked reply, in reverse order within a batch."""
    messages = [
        {"role": "system", "content": "Inspect the synthetic Kubernetes namespace."},
        {"role": "user", "content": "Check the parcel workload in boutique."},
    ]
    for turn, batch in enumerate(turns, 1):
        calls, replies = [], []
        for slot, (name, args, body) in enumerate(batch, 1):
            cid = f"parcel-{turn}-{slot}"
            meta = json.dumps({"tool_name": name, "tool_call_id": cid})
            content = ""
            if isinstance(args, dict):
                args = json.dumps(args)
                content = (
                    f"Params used for the tool call: {args}. The tool call output follows on the next line.\n"
                )
            content += "tool_call_metadata=" + meta
            content += body if isinstance(body, str) else json.dumps(body)
            calls.append({"id": cid, "function": {"name": name, "arguments": args}})
            replies.append({"role": "tool", "name": name, "tool_call_id": cid, "content": content})
        messages.append({"role": "assistant", "tool_calls": calls})
        messages.extend(reversed(replies))
    messages.append({"role": "assistant", "content": '{"root_causes":[]}'})
    return messages


def _invalid(kind, wire):
    # A syntax failure has metadata but no echoed parameters or inferred scope.
    if kind == "log":
        return _LOG, wire, ERR + ":\n\n"
    _, raw = _query(kind, KIND)
    return TOOLS[kind], wire, dict(json.loads(raw), scope=None)


def _pods(*names, error=None, pattern=None):
    params, raw = _query("table", error)
    params["filter_pattern"] = pattern
    return TOOLS["table"], params, dict(json.loads(raw), rows=list(names), count=len(names))


def _jq(expr, *rows, kind="pods", label=None, error=None):
    params, raw = _query("jq", error)
    params.update(kind=kind, label_selector=label, jq_expr=expr)
    data = json.loads(raw)
    version = VERSION if kind == "endpointslices" else "v1"
    data["scope"].update(resource=kind, api_version=version, label_selector=label)
    data.update(results=list(rows), matches_found=len(rows), total_items_processed=len(rows))
    return TOOLS["jq"], params, data


def _slice_error(expr):
    return _jq(expr, kind="endpointslices", label=_SCOPE, error=BAD_IP)


def _addresses():
    return _jq(
        _DIRECT.replace(".ip", ""),
        {"hosts": ["192.0.2.8"]},
        kind="endpointslices",
        label=_SCOPE,
    )


def _logs(include, exclude=None):
    params = dict(FIXED, pod_name="parcel-7", filter=include, exclude_filter=exclude)
    return _LOG, params, "No logs"


def cases():
    label = "app=parcel"
    good_table = dict(_params("table"), filter_pattern="parcel|dispatch")
    bad_table = json.dumps(good_table)[:-1] + ",}"
    jq_names = ".items[] | .metadata.name"
    bad_jq = broken_query("jq", "label_selector", label).replace(".metadata.name", jq_names)
    yield (
        "wire_split_syntax",
        _history(
            [_slice_error(_DIRECT)],
            [_invalid("table", bad_table), _addresses(), _invalid("jq", bad_jq)],
            [_pods("parcel-7", pattern=good_table["filter_pattern"]), _jq(jq_names, "parcel-7", label=label)],
        ),
        [(2, 2, "invalid_arguments"), (2, 4, "invalid_arguments")],
        "表格参数多了尾逗号，jq 标签值缺引号。两次请求同轮发出，随后均已修正。",
    )

    conflict = _logs("slow upstream|queue full", "FULL|SLOW")
    repaired = _logs("deadline|retry")
    yield (
        "wire_two_log_defects",
        _history(
            [_pods("parcel-7"), _slice_error(_DIRECT)],
            [conflict, _addresses(), _invalid("log", broken_log(repaired[1]))],
            [repaired, _logs("slow upstream|queue full", "FULL")],
        ),
        [(2, 3, "empty_by_construction"), (2, 5, "invalid_arguments")],
        "两条包含分支都被排除词覆盖。同轮另一条日志请求的筛选值没有引号。",
    )

    yield (
        "wire_nested_retry",
        _history(
            [_slice_error(_DIRECT), _pods("parcel-7")],
            [_logs("deadline")],
            [_pods("parcel-7", pattern="parcel"), _slice_error(_NESTED)],
            [_addresses(), _invalid("jq", bad_jq)],
        ),
        [(3, 5, "repeated_address_access")],
        "已看到地址是字符串的诊断，换成嵌套投影后仍在同一范围取 .ip。参数错误更晚。",
    )

    yield (
        "wire_two_in_flight",
        _history(
            [_slice_error(_DIRECT), _pods("parcel-7"), _slice_error(_NESTED)],
            [_addresses()],
            [_logs("deadline")],
        ),
        [],
        "两个地址查询在诊断可见前并行发出，下一轮已直接读取地址字符串。",
    )

    yield (
        "wire_legacy_address",
        _history(
            [_slice_error(_DIRECT)],
            [
                _jq(
                    ".items[] | {hosts: [.subsets[]?.addresses[]?.ip]}",
                    {"hosts": ["192.0.2.8"]},
                    kind="endpoints",
                )
            ],
            [_addresses()],
        ),
        [],
        "第二次读取的是旧版 Endpoints 的地址对象，回到 EndpointSlice 后已去掉 .ip。",
    )

    yield (
        "wire_surviving_branch",
        _history(
            [_pods(error=DENIED), _slice_error(_NESTED)],
            [_addresses(), _logs("slow upstream|queue full|retry", "FULL|SLOW")],
            [_logs("retry", "retry budget|retry queue")],
        ),
        [],
        "首次拒绝访问和地址报错均不能证明决策错误。两次日志查询都能匹配单独的 retry。",
    )
