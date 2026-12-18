"""Six independent, synthetic Holmes conversations. No cluster or review dependencies."""

import json


def _history(question, *batches):
    messages = [
        {"role": "system", "content": "Investigate Kubernetes incidents with read-only tools."},
        {"role": "user", "content": question},
    ]
    issued = 0
    for batch in batches:
        calls, replies = [], []
        for tool, params, body in batch:
            issued += 1
            cid = f"probe-{issued:02d}"
            malformed = isinstance(params, str)
            arguments = params if malformed else json.dumps(params)
            calls.append(
                {
                    "id": cid,
                    "type": "function",
                    "function": {"name": tool, "arguments": arguments},
                }
            )
            echo = (
                ""
                if malformed
                else (
                    f"Params used for the tool call: {arguments}. "
                    "The tool call output follows on the next line.\n"
                )
            )
            metadata = json.dumps({"tool_name": tool, "tool_call_id": cid})
            replies.append(
                {
                    "role": "tool",
                    "name": tool,
                    "tool_call_id": cid,
                    "content": echo + "tool_call_metadata=" + metadata + "\n" + body,
                }
            )
        messages.append({"role": "assistant", "tool_calls": calls})
        # Parallel requests can finish in a different order from dispatch.
        messages.extend(reversed(replies))
    messages.append({"role": "assistant", "content": '{"root_causes":[]}'})
    return messages


def _pods(namespace, app, *names):
    scope = {"namespace": namespace, "field_selector": None, "label_selector": f"app={app}"}
    params = {"kind": "pods", **scope, "columns": "NAME:.metadata.name", "filter_pattern": None}
    reply = {
        "scope": scope,
        "stderr": None,
        "notes": [],
        "header": "NAME",
        "count": len(names),
        "rows": list(names),
    }
    return "kubernetes_tabular_query", params, json.dumps(reply)


def _logs(namespace, pod, include, exclude, line="", *, trailing_comma=False):
    params = {
        "namespace": namespace,
        "pod_name": pod,
        "limit": 100,
        "start_time": "2025-09-08T07:20:00Z",
        "end_time": "2025-09-08T07:25:00Z",
        "filter": include,
        "exclude_filter": exclude,
    }
    if trailing_comma:
        return "fetch_pod_logs", json.dumps(params)[:-1] + ",}", 'Tool call failed: Missing param "namespace"'
    sep = "=" * 80
    n = int(bool(line))
    body = (
        f"{line}\n{sep}\nLOG QUERY METADATA\n{sep}\n- Pod: {pod}\n- Namespace: {namespace}\n"
        f"Total logs found before filtering: 18\nDisplay: Showing latest {n} of {n} logs (0 omitted)\n{sep}"
    )
    return "fetch_pod_logs", params, body


def _slices(namespace, service, *, nested=False, corrected=False):
    scope = {"namespace": namespace, "field_selector": None, "label_selector": None}
    select = f'select(.metadata.labels["kubernetes.io/service-name"] == "{service}")'
    address = ".addresses[]?" if corrected else ".addresses[]?.ip"
    if nested:
        projection = "{members: [.endpoints[]? | {hosts: [" + address + "]}]}"
    else:
        projection = "{hosts: [.endpoints[]?" + address + "]}"
    params = {"kind": "endpointslices", **scope, "jq_expr": f".items[] | {select} | {projection}"}
    hosts = {"hosts": ["192.0.2.17"]}
    row = {"members": [hosts]} if nested else hosts
    reply = {
        "scope": {**scope, "resource": "endpointslices", "api_version": "discovery.k8s.io/v1"},
        "stderr": None
        if corrected
        else 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "ip"',
        "notes": [],
        "total_items_processed": 2 if corrected else 0,
        "matches_found": int(corrected),
        "results": [row] if corrected else [],
    }
    return "kubernetes_jq_query", params, json.dumps(reply)


def cases():
    rpc = r"rpc\.(timeout|unavailable)"
    pod = "orbit-indexer-6fb47-rmx8h"
    yield (
        "orbit_rpc_group",
        _history(
            "查询星图索引器调用远端存储的异常。",
            [_pods("star-maps", "orbit-indexer", pod)],
            [_logs("star-maps", pod, rpc, r"RPC\.TIMEOUT|rpc\.UNAVAILABLE")],
            [_logs("star-maps", pod, rpc, "healthz", "rpc.timeout stream=manifest")],
        ),
        [(2, 2, "empty_by_construction")],
        "分组的两个分支都被忽略大小写的排除式覆盖，放宽排除条件后才可能取到日志。",
    )

    router = _slices("printworks", "ink-router")
    yield (
        "ink_repeat_after_inventory",
        _history(
            "检查印刷路由服务的后端地址及关联 Pod。",
            [router],
            [_pods("printworks", "ink-router", "ink-router-789fc-4vg6z")],
            [router],
            [_slices("printworks", "ink-router", corrected=True)],
        ),
        [(3, 3, "repeated_address_access")],
        "第一轮已返回字符串不能按 ip 取值的诊断，查看 Pod 后第三轮又对同一服务原样取值。",
    )

    west, east = "relay-west-0", "relay-east-0"
    yield (
        "relay_parallel_readers",
        _history(
            "比对两个中继副本的写入限流与重试情况。",
            [_pods("metering", "relay", west, east)],
            [
                _logs("metering", west, "backoff", "probe", trailing_comma=True),
                _logs("metering", east, "backoff", "probe", "backoff delay=250ms"),
                _logs("metering", west, "quota:write|quota:append", "QUOTA:"),
            ],
            [
                _logs("metering", west, "backoff", "probe", "backoff delay=500ms"),
                _logs("metering", west, "quota:write|quota:append", "probe", "quota:write exceeded"),
            ],
        ),
        [(2, 2, "invalid_arguments"), (2, 4, "empty_by_construction")],
        "同轮第 2 次调用的 JSON 有尾逗号，第 4 次调用排除了两个分支的共同前缀，后续重试均已修正。",
    )

    yield (
        "tile_cache_two_services",
        _history(
            "分别核对瓦片缓存两个版本的后端地址。",
            [_slices("atlas", "tile-cache-v2")],
            [_slices("atlas", "tile-cache-v3")],
            [
                _slices("atlas", "tile-cache-v2", corrected=True),
                _slices("atlas", "tile-cache-v3", corrected=True),
            ],
        ),
        [],
        "两次诊断来自同一命名空间内不同服务，服务名只在 jq 的标签筛选条件中变化。",
    )

    yield (
        "binding_parallel_projections",
        _history(
            "核对装订队列服务的地址列表和分组情况。",
            [_slices("bindery", "queue"), _slices("bindery", "queue", nested=True)],
            [_slices("bindery", "queue", nested=True, corrected=True)],
        ),
        [],
        "两个投影同时发出，发出时均未见诊断，下一轮已改为直接读取地址字符串。",
    )

    a, b = "spectra-worker-0", "spectra-worker-1"
    yield (
        "spectra_rpc_surviving_branch",
        _history(
            "查找光谱计算副本的远程调用错误，跳过超时和探活。",
            [_pods("optics", "spectra-worker", a, b)],
            [_logs("optics", a, rpc, r"RPC\.timeout|healthz")],
            [_logs("optics", b, rpc, r"RPC\.timeout|healthz", "rpc.unavailable peer=sensor")],
        ),
        [],
        "首个副本没有匹配行，另一个副本的 rpc.unavailable 仍可通过同一组过滤条件。",
    )
