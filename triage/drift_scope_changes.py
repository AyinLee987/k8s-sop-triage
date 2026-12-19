"""Read-only comparisons before a first same-target follow-up. Never return raw arguments."""

from __future__ import annotations

import json

from triage import (
    decision_drift,
    dispatch_arguments,
    drift_guidance,
    drift_repair,
    drift_revision,
    holmes_io,
    metadata_projection,
    query_review,
)
from triage.dispatch_review import _require as require


def _same(fn, other):
    if fn["name"] != other["name"]:
        return False
    left = query_review._object(fn["arguments"])
    right = query_review._object(other["arguments"])
    return left is not None and right is not None and holmes_io._same_json(left, right)


def _available(prefix):
    """Check this batch before assessing any later choice. Never continue an edited history."""
    source = drift_repair._Batch(prefix)
    available = {}
    facts = drift_repair._inspect(source, candidates=available)
    calls = prefix[-1]["tool_calls"]
    proposals = {}
    for row in facts["actions"]:
        label, n, pos = row["check"], row["issued"], row["position"]
        offers = {}
        if label == "shared_revision_query":
            offer = proposals[row["same_as_issued"]]["confirm_revision_query"]
            offers["confirm_revision_query"] = offer
        elif n in available:
            choice = available[n]
            if label == "confirm_revision_query":
                offer = {
                    "name": choice.summary()["tool"],
                    "arguments": json.dumps(choice.params, allow_nan=False),
                }
            else:
                offer = choice.history[-1]["tool_calls"][pos - 1]["function"]
            offers[label] = offer
        if row["kind"] == "metadata_path":
            table = drift_repair.preview_revision_table(prefix, compacted=False, issued=n)
            if table.replacement:
                offers[table.state] = table.replacement
        for key, fn in offers.items():
            checked = drift_revision._compare(source, issued=n, replacement=fn)
            require(checked["state"] == "compared" and checked["position"] == pos)
            require(checked["before"] == [row["kind"]] and not checked["after"])
            require(not checked["changes"] and not checked["peers_changed"])
            require(not _same(calls[pos - 1]["function"], fn))
            if key in ("confirm_revision_table", "review_row_filter"):
                require(checked.get("column_edit") == "escape_revision")
                require(checked["confirm"] == (["row_filter"] if key == "review_row_filter" else []))
            else:
                require(checked["confirm"] == drift_guidance._CONFIRM[key])
                require(checked["tool_changed"] == (key == "confirm_revision_query"))
                if key == "address":
                    require(checked.get("verified_edit") == "drop_ip")
        proposals[n] = offers
    return facts, proposals


def _target(fn):
    if fn["name"] == drift_revision._LOG:
        group, key = "log", "pod_name"
    elif fn["name"] in query_review.TOOLS:
        group, key = "query", "kind"
    else:
        return None
    args = query_review._object(fn["arguments"])
    if not args or not decision_drift._namespace(args.get("namespace")) or args["namespace"] == "null":
        return None
    if type(args.get(key)) is not str or not args[key].strip() or args[key] == "null":
        return None
    return group, args["namespace"], args[key]


def _explicit_name(fn):
    """A veto only. Use the actual arguments, never a repaired version or a jq predicate."""
    if not (query := drift_revision._query(fn, source=False)):
        return None
    return metadata_projection.single_name(query[1])


def _first(calls, turn, target, *, named):
    require(target is not None)
    # _coordinates emits in issue order. No later batch can add a tie.
    peers = []
    for n, (t, fn) in calls.items():
        if peers and t > peers[0][0]:
            break
        if t > turn and _target(fn) == target:
            # A query restricted to another object must not consume this
            # source's first comparison. An unknown scope still competes.
            if named is not None and _explicit_name(fn) not in (None, named):
                continue
            peers.append((t, n, fn))
    return peers


def _difference(prefix, origin, options, fn):
    number = origin["issued"]
    compared = drift_revision.compare(prefix, compacted=False, issued=number, replacement=fn)
    if compared["state"] == "invalid":
        return {"state": "invalid"}
    require(compared["turn"] == origin["turn"] and compared["before"] == [origin["kind"]])
    info = {
        "state": compared["state"],
        "switch": compared["tool_changed"],
        "cleared": not compared["after"],
        "peers_changed": compared["peers_changed"],
        "changes": [[r["field"], r["change"]] for r in compared.get("changes", [])],
        "confirm": compared.get("confirm", []),
    }
    if ["field_selector", "changed"] in info["changes"] and (named := _explicit_name(fn)):
        original = prefix[-1]["tool_calls"][compared["position"] - 1]["function"]
        if _explicit_name(original) == named:
            info["equivalent_name_selector"] = True
    # These proposals are issued only for the exact defective ReplicaSet column.
    # A field can be understood even when a comparison of the entire projection cannot.
    if (
        origin["kind"] == "metadata_path"
        and info["state"] == "partial"
        and options.keys() & {"confirm_revision_query", "confirm_revision_table", "review_row_filter"}
        and query_review.TOOLS.get(fn["name"]) == "jq"
        and (params := query_review._object(fn["arguments"]))
        and (detail := metadata_projection.revision_request(params))
    ):
        info["revision_request"] = detail
        if metadata_projection.name_conflict(params):
            info["name_conflict"] = True
    # Full parameter presence is compared against a preview of the SAME tool.
    # Never disclose raw field names outside the supported schemas.
    same = [offer for offer in options.values() if fn["name"] == offer["name"]]
    if not same:
        info["candidate"] = "no_same_tool"
        return info
    require(len(same) == 1)
    offer = same[0]
    before = query_review._object(offer["arguments"])
    after = query_review._object(fn["arguments"])
    require(before and after)
    known = (
        drift_revision._FIELDS
        if fn["name"] == drift_revision._LOG
        else query_review._FIELDS[query_review.TOOLS[fn["name"]]]
    )
    if not (before.keys() | after.keys()) <= set(known):
        info["candidate"] = "unknown_keys"
        return info
    presence = sorted(before.keys() ^ after.keys())
    changed = sorted(k for k in before.keys() & after.keys() if not holmes_io._same_json(before[k], after[k]))
    info.update(presence=presence, changed=changed, candidate="different" if presence or changed else "exact")
    require((info["candidate"] == "exact") == _same(offer, fn))
    return info


def _coordinates(history):
    calls, ends = {}, {}
    for i, m in enumerate(history):
        if m["role"] != "assistant":
            continue
        turn = len(ends) + 1
        ends[turn] = i + 1
        for c in m.get("tool_calls") or ():
            calls[len(calls) + 1] = (turn, c["function"])
    return calls, ends


_TITLES = {
    "invalid_arguments": "参数格式",
    "literal_log_time": "日志时间",
    "invalid_column_path": "表格列路径",
    "metadata_path": "元数据路径",
    "repeated_address_access": "地址取值",
}
_FIELDS = {
    "filter": "包含条件",
    "exclude_filter": "排除条件",
    "filter_pattern": "表格行筛选",
    "start_time": "起点",
    "end_time": "终点",
    "limit": "行数上限",
    "label_selector": "标签选择器",
    "field_selector": "字段选择器",
    "selector_app": "应用选择器",
    "service_port": "服务端口",
    "replicas": "副本数",
    "ready_replicas": "就绪副本数",
    "revision": "发布序号",
    "image": "镜像",
    "object_name": "对象名",
    "created": "创建时刻",
    "target_port": "目标端口",
    "object_label_app": "对象标签",
    "service_type": "服务类型",
    "cluster_ip": "集群 IP",
    "object_namespace": "对象命名空间",
    "phase": "阶段",
}
_OPERATIONS = {"changed": "改了", "removed": "少了", "added": "新增了"}


_REVISION = {
    "key": "这条查询指定了 ReplicaSet 顶层的发布序号键。是否有值要看回包。",
    "map": "这条查询选取了 ReplicaSet 顶层的全部注解。请在回包中核对发布序号。",
    "not_projected": "这条查询没有选取 ReplicaSet 顶层的发布序号。",
}


def _note(row, peer):
    noun = "同名 Pod" if row["target"] == "log" else "同种资源"
    title = _TITLES.get(row["kind"], "工具参数")
    text = f"第 {row['turn']} 轮 #{row['issued']} 的{title}有问题。第 {peer['turn']} 轮 #{peer['issued']} 拟查同一命名空间内的{noun}。"
    if peer["state"] == "invalid":
        return text + "无法比较两次请求。"
    if peer["switch"]:
        text += "已换工具。"
    if peer.get("equivalent_name_selector"):
        text += "两次 API 字段选择器的等号写法不同，指定的名称相同。"
    for op, label in _OPERATIONS.items():
        fields = [
            _FIELDS.get(name, "查询字段")
            for name, change in peer["changes"]
            if change == op and not (name == "field_selector" and peer.get("equivalent_name_selector"))
        ]
        if fields:
            text += "与原请求相比，" + label + "、".join(fields) + "。"
    if not peer["cleared"]:
        text += "放回原位置仍有问题。"
    if peer["peers_changed"]:
        text += "若换回原位置，原批其他请求的提示也会变。"
    if peer.get("name_conflict"):
        if peer["revision_request"]["target"] == "not_projected":
            text += _REVISION["not_projected"]
        text += metadata_projection.NAME_CONFLICT
    elif detail := peer.get("revision_request"):
        text += _REVISION[detail["target"]]
        if detail["selected"]:
            text += "查询还按对象名筛选。"
        text += "其余字段是否保留尚未核实。"
    elif peer["state"] == "unresolved" or "projection" in peer["confirm"]:
        text += "尚不能确认所需字段是否保留。"
    if "end_time" in peer["confirm"]:
        text += "请核对统计时段。"
    if "row_filter" in peer["confirm"]:
        text += "请核对显示对象。"
    if "service_port" in peer["confirm"]:
        text += "请核对要查的端口范围。"
    if peer["candidate"] == "exact":
        text += "与当时的一份预览参数一致，仍需看回包。"
    return text


def _known_target(fn):
    if target := _target(fn):
        return target
    issue = dispatch_arguments.diagnose(fn)
    if issue and issue.quoted:
        return _target({"name": fn["name"], "arguments": issue.quoted})
    return None


def _possible(prefix):
    """Cheap necessary conditions for stateless readers. Never use this as a finding."""
    from triage import (
        decision_columns,
        decision_log_time,
        decision_metadata,
        endpoint_retry,
    )

    targets = {_target(c["function"]) for c in prefix[-1]["tool_calls"]} - {None}
    if not targets:
        return False
    for message in prefix[:-1]:
        if message["role"] != "assistant":
            continue
        for call in message.get("tool_calls") or ():
            fn = call["function"]
            target = _target(fn)
            if not target:
                # A broken quoted value can still supply a recoverable target.
                if _known_target(fn) in targets:
                    return True
                continue
            if target not in targets:
                continue
            # All remaining supported origins require one of these draft shapes.
            if target[0] == "log":
                if decision_log_time._fields(call):
                    return True
            elif query_review.TOOLS[fn["name"]] == "jq":
                if target[2].lower() == endpoint_retry._RESOURCE:
                    return True
            elif decision_columns._draft(call) or decision_metadata._draft(call):
                return True
    return False


def _latest(prefix, first, turn):
    """Only the host-verified prefix and private first set, never a display or future receipt."""
    result = {"turn": turn, "links": []}
    if not first or first[0]["turn"] >= turn:
        return result
    current = {_target(c["function"]) for c in prefix[-1]["tool_calls"]} - {None}
    if not current:
        return result
    calls, ends = _coordinates(prefix)
    require(len(ends) == turn)
    frozen = None
    by_target = {}
    for source in first:
        origin, n = source["turn"], source["issued"]
        require(origin == first[0]["turn"])
        if source["verified_by"] != "draft" or n is None or source["kind"] not in _TITLES:
            continue
        require(calls[n][0] == origin)
        target = _known_target(calls[n][1])
        if target not in current:
            continue
        named = _explicit_name(calls[n][1])
        key = (target, named)
        if key not in by_target:
            by_target[key] = _first(calls, origin, target, named=named)
        peers = by_target[key]
        if not peers or peers[0][0] != turn:
            continue
        original = prefix[: ends[origin]]
        if frozen is None:
            frozen = _available(original)
        facts, proposals = frozen
        require(any(r["issued"] == n and r["kind"] == source["kind"] for r in facts["actions"]))
        options = proposals[n]
        if not options:
            continue
        require({_target(fn) for fn in options.values()} == {target})
        row = {"turn": origin, "issued": n, "kind": source["kind"], "target": target[0]}
        for t, k, fn in peers:
            comparison = {"turn": t, "issued": k, **_difference(original, source, options, fn)}
            result["links"].append(
                {"source": row.copy(), "current": comparison, "note": _note(row, comparison)}
            )
    return result
