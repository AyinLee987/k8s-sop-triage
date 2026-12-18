"""Eight synthetic dispatch prefixes. No model, archive or cluster is needed."""

import json

_EMPTY = "empty_by_construction"
_REPEAT = "repeated_address_access"
_BAD_IP = 'jq expression failed: jq: error (at <stdin>:1): Cannot index string with string "ip"'
_PATH = ".items[] | {backends: [.endpoints[]?.addresses[]?.ip]}"
_NAMED = ".items[] | {slice: .metadata.name, targets: [.endpoints[]?.addresses[]?.ip]}"
_DIRECT = ".items[] | {backends: [.endpoints[]?.addresses[]?]}"
_PODS = "POD:.metadata.name,IMAGE:.spec.containers[0].image"


def _logs(include, exclude, pod="ledger-0", start="-900"):
    args = {
        "namespace": "payments",
        "pod_name": pod,
        "filter": include,
        "exclude_filter": exclude,
        "start_time": start,
        "end_time": None,
        "limit": 25,
    }
    return "fetch_pod_logs", args, None


def _slices(expr, service="ledger", *, error=None):
    scope = {
        "namespace": "payments",
        "field_selector": None,
        "label_selector": "kubernetes.io/service-name=" + service,
    }
    args = dict(kind="endpointslices", jq_expr=expr, **scope)
    data = {
        "scope": dict(resource="endpointslices", api_version="discovery.k8s.io/v1", **scope),
        "stderr": error,
        "notes": [],
        "total_items_processed": 0 if error else 1,
        "matches_found": 0,
        "results": [],
    }
    return "kubernetes_jq_query", args, data


def _pods(*, second_image=False):
    scope = {"namespace": "payments", "label_selector": "app=ledger", "field_selector": None}
    columns = _PODS + (",SIDECAR:.spec.containers[1].image" if second_image else "")
    args = dict(kind="pods", columns=columns, filter_pattern=None, **scope)
    if second_image:
        data = {
            "scope": scope,
            "stderr": "error: array index out of bounds: index 1, length 1",
            "header": None,
            "count": 0,
            "rows": [],
            "notes": [],
        }
    else:
        data = {
            "scope": scope,
            "stderr": None,
            "header": "POD   IMAGE",
            "count": 1,
            "rows": ["ledger-0   registry.example/ledger:v3"],
            "notes": [],
        }
    return "kubernetes_tabular_query", args, data


def _prefix(*rounds):
    """Finish every earlier round in reverse reply order. Stop before the final dispatch."""
    messages = [
        {"role": "system", "content": "Use read-only Kubernetes tools to investigate incidents."},
        {
            "role": "user",
            "content": "Investigate intermittent ledger timeouts and settlement retries in payments.",
        },
    ]
    serial = 0
    for turn, batch in enumerate(rounds, 1):
        calls, replies = [], []
        for name, args, data in batch:
            serial += 1
            cid = f"call_pay_{serial}"
            encoded = json.dumps(args)
            calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": encoded}})
            if turn < len(rounds):
                assert data is not None
                meta = json.dumps({"tool_name": name, "tool_call_id": cid})
                content = (
                    f"Params used for the tool call: {encoded}. "
                    f"The tool call output follows on the next line.\n"
                    f"tool_call_metadata={meta}{json.dumps(data)}"
                )
                replies.append({"role": "tool", "name": name, "tool_call_id": cid, "content": content})
        messages.append({"role": "assistant", "content": "", "tool_calls": calls})
        messages.extend(reversed(replies))
    return messages


def cases():
    # The same exclusion is applied to two similar searches. Only one loses every branch.
    yield (
        "ledger_exclusion_covers_both_events",
        _prefix([_logs("ledger timeout|ledger refused", "healthz|ledger")]),
        [(1, 1, _EMPTY)],
        "两个候选短语都包含 ledger，排除 ledger 后没有任何匹配行能留下。",
    )
    yield (
        "settlement_branch_survives",
        _prefix([_logs("ledger timeout|settlement refused", "healthz|ledger")]),
        [],
        "只有 settlement refused 的一行能通过，排除条件只覆盖了第一个分支。",
    )
    # Log windows and calls within a batch are independent. Positions count issued calls.
    yield (
        "two_filtered_windows_around_live_search",
        _prefix(
            [_pods()],
            [
                _logs("deadline|unavailable", "unavailable|healthz|deadline", start="-300"),
                _logs("retry", "retry accepted", pod="settler-0"),
                _logs("commit denied", "commit denied", start="-3600"),
            ],
        ),
        [(2, 2, _EMPTY), (2, 4, _EMPTY)],
        "第 2 和第 4 个请求分别排除了全部候选项。第 3 个请求仍能返回 retry failed。",
    )
    yield (
        "remove_optional_sidecar_column",
        _prefix([_pods(second_image=True)], [_pods(), _logs("timeout", "timeout recovered")]),
        [],
        "删去越界的容器列是可用的缩减查询，另一个请求仍能匹配 timeout waiting for ledger。",
    )
    # No operation can use a sibling's future error. The subsequent direct read is a fix.
    yield (
        "parallel_first_attempts_then_direct_read",
        _prefix([_slices(_PATH, error=_BAD_IP), _slices(_NAMED, error=_BAD_IP)], [_slices(_DIRECT)]),
        [],
        "同轮发出的两次取值都早于错误回包。下一轮已经改为直接读取地址字符串。",
    )
    yield (
        "same_namespace_other_service",
        _prefix([_slices(_PATH, error=_BAD_IP)], [_slices(_PATH, service="settler")]),
        [],
        "先前的错误来自 ledger 服务，本次选择 settler，命名空间相同不能证明查询范围相同。",
    )
    # A successful unrelated lookup does not change what is known about ledger addresses.
    yield (
        "renamed_projection_after_image_lookup",
        _prefix([_slices(_PATH, error=_BAD_IP)], [_pods()], [_slices(_NAMED)]),
        [(3, 3, _REPEAT)],
        "同一服务的地址字符串已经触发 ip 索引错误。添加切片名和改输出字段仍保留了该访问。",
    )
    yield (
        "mixed_batch_after_reversed_replies",
        _prefix(
            [_slices(_NAMED, error=_BAD_IP), _pods()],
            [
                _logs("commit timeout|write refused", "refused|timeout"),
                _slices(_DIRECT),
                _slices(_NAMED),
            ],
        ),
        [(2, 3, _EMPTY), (2, 5, _REPEAT)],
        "日志两个分支分别必含 timeout 或 refused。第 4 个调用已修正，第 5 个仍重复已报错的访问。",
    )
