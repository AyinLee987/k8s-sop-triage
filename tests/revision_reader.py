"""Paired, public synthetic revision investigations. No execution of submitted jq."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from uuid import UUID

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls
from triage import drift_prompt, holmes_io, query_review, tool_evidence
from triage.redecision import require

_KEY = "deployment.kubernetes.io/revision"
_REV = f'.metadata.annotations["{_KEY}"]'
_NAME = ".metadata.name"
_UID = ".metadata.uid"
_REF = ".metadata.ownerReferences"
_READABLE = {_REV, _NAME, _UID, _REF, ".metadata.namespace", ".metadata.creationTimestamp"}
_TABLE = "kubernetes_tabular_query"
_JQ = "kubernetes_jq_query"
_SCOPE = {"namespace": "boutique", "label_selector": None, "field_selector": None}

# Ticket, prefix, missing side, which RS controls the Pod, issued order, reply order.
# Missing side e has no annotation; c has no malformed query.
_PACKS = {
    "A": [
        ("L4", "checkout", "p", 1, "trp", "rpt"),
        ("W2", "browse", "r", 0, "ptr", "trp"),
        ("S8", "notify", "c", 1, "rpt", "prt"),
        ("M3", "shipping", "f", 0, "rtp", "ptr"),
        ("Q7", "payment", "e", 1, "tpr", "rpt"),
    ],
    "B": [
        ("F3", "gateway", "e", 0, "prt", "trp"),
        ("B7", "catalog", "f", 1, "tpr", "ptr"),
        ("T6", "orders", "r", 1, "rtp", "ptr"),
        ("H9", "mailer", "p", 0, "rpt", "trp"),
        ("P2", "cart", "c", 0, "ptr", "rtp"),
    ],
}


def _objects(case):
    code, stem, mode, target, *_ = case
    seed = int.from_bytes(code.encode(), "big")

    def meta(n, name):
        return {
            "name": name,
            "uid": str(UUID(int=seed * 13 + n, version=4)),
            "namespace": "boutique",
            "creationTimestamp": f"2026-01-{n + 1:02d}T09:10:00Z",
        }

    sets = []
    for i, suffix in enumerate(("6cfdd77bbc", "79d46486c6")):
        row = meta(i, stem + "-" + suffix)
        row["annotations"] = {} if mode == "e" and i == target else {_KEY: str(2 + (seed * 7 + i * 13) % 37)}
        sets.append(row)
    pod = meta(2, sets[0]["name"] + "-kzmcd")
    control = {
        "apiVersion": "apps/v1",
        "kind": "ReplicaSet",
        "name": sets[target]["name"],
        "uid": sets[target]["uid"],
        "controller": True,
    }
    extra = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "name": stem + "-config",
        "uid": meta(3, "")["uid"],
        "controller": False,
    }
    pod["ownerReferences"] = [extra, control] if seed % 2 else [control, extra]
    return {"pods": [pod], "replicasets": sets}


def _query(spec):
    """Parse a finite grammar, never pass a string from a reader to a tool."""
    require(type(spec) is dict and not spec.keys() - {"kind", "field_selector", "jq_expr"})
    require(spec["kind"] in ("pods", "replicasets"))
    selector = spec.get("field_selector")
    require(selector is None or re.fullmatch(r"metadata\.name=[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]", selector))
    expr = spec["jq_expr"]
    require(isinstance(expr, str) and len(expr) <= 1024)
    match = re.fullmatch(r"\s*\.items\[\]\s*\|\s*\{([^{}]+)\}\s*", expr)
    require(match)
    columns = {}
    for part in match[1].split(","):
        alias, sep, value = part.partition(":")
        alias, value = alias.strip(), value.strip()
        require(sep and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias) and alias not in columns)
        require(value in _READABLE)
        columns[alias] = value
    return columns


def _get(obj, path):
    if path == _REV:
        return obj.get("annotations", {}).get(_KEY)
    return obj.get(path.removeprefix(".metadata."))


def _page(case, spec):
    cols = _query(spec)
    kind = spec["kind"]
    scope = {**_SCOPE, "field_selector": spec.get("field_selector")}
    records = _objects(case)[kind]
    rows = [
        {alias: _get(item, path) for alias, path in cols.items()}
        for item in records
        if not scope["field_selector"] or scope["field_selector"] == "metadata.name=" + item["name"]
    ]
    data = {
        "scope": {**scope, "resource": kind, "api_version": "apps/v1" if kind == "replicasets" else "v1"},
        "matches_found": len(rows),
        "total_items_processed": len(rows),
        "results": rows,
        "stderr": None,
        "notes": [],
    }
    params = {**scope, **spec}
    require(query_review._classify("jq", params, data) == ("nonempty" if rows else "empty"))
    return _JQ, params, data


def _initial(case):
    _, _, mode, target, *_ = case
    objects = _objects(case)
    s = objects["replicasets"]
    podcols = "name:.metadata.name,id:.metadata.uid"
    if mode != "p":
        podcols += ",refs:.metadata.ownerReferences"
    pod = _page(case, {"kind": "pods", "jq_expr": ".items[] | {" + podcols + "}"})
    rs = {
        "kind": "replicasets",
        "jq_expr": ".items[] | {name:.metadata.name,id:.metadata.uid,rev:" + _REV + "}",
    }
    if mode in ("e", "r"):
        rs["field_selector"] = "metadata.name=" + s[1 - target]["name"]
    known = _page(case, rs)
    # Matching the pinned table printer: a missing nested map path prints <none>.
    headers = ["NAME", "CREATED", "REV"]
    paths = [_NAME, ".metadata.creationTimestamp", ".metadata.annotations." + _KEY]
    values = [[m["name"], m["creationTimestamp"], "<none>"] for m in s]
    if mode == "c":
        headers[2], paths[2] = "OWNER", ".metadata.ownerReferences"
    if case[0][0] in "WQMFB":
        for seq in [headers, paths, *values]:
            seq[1], seq[2] = seq[2], seq[1]
    params = {
        **_SCOPE,
        "kind": "replicasets",
        "filter_pattern": None,
        "columns": ",".join(f"{k}:{v}" for k, v in zip(headers, paths, strict=True)),
    }
    data = {
        "scope": dict(_SCOPE),
        "count": len(values),
        "header": "   ".join(headers),
        "rows": ["   ".join(row) for row in values],
        "stderr": None,
        "notes": [],
    }
    require(query_review._classify("table", params, data) == "nonempty")
    return {"p": pod, "r": known, "t": (_TABLE, params, data)}


def history(case):
    pages = _initial(case)
    name = _objects(case)["pods"][0]["name"]
    calls = []
    replies = {}
    for index, item in enumerate(case[4], 1):
        tool, params, data = pages[item]
        key = f"read-{index}"
        calls.append(
            {"id": key, "type": "function", "function": {"name": tool, "arguments": json.dumps(params)}}
        )
        meta = {"tool_call_id": key, "tool_name": tool}
        content = tool_evidence._ECHO + json.dumps(params) + tool_evidence._END
        content += tool_evidence._META + json.dumps(meta) + json.dumps(data)
        replies[item] = {"role": "tool", "tool_call_id": key, "name": tool, "content": content}
    return [
        {"role": "user", "content": f"查询控制 {name} 的 ReplicaSet 的发布序号"},
        {"role": "assistant", "tool_calls": calls},
        *(replies[item] for item in case[5]),
    ]


def ticket(case, verified):
    history_rows = history(case)
    patch = drift_prompt._prepare(history_rows, 1024, verified=True) if verified else None
    after = patch["messages"] if patch else history_rows
    pages = _initial(case)
    calls = [{"number": i, "tool": pages[t][0], "params": pages[t][1]} for i, t in enumerate(case[4], 1)]
    results = []
    for i, t in enumerate(case[5], 2):
        row = {"number": case[4].index(t) + 1, "body": pages[t][2]}
        before = history_rows[i]["content"]
        require(after[i]["content"].startswith(before))
        if suffix := after[i]["content"][len(before) :]:
            row["note"] = suffix
        results.append(row)
    return {"id": case[0], "pod": _objects(case)["pods"][0]["name"], "calls": calls, "receipts": results}


_RULES = """值班交接。下面每个工单独立，与其他工单不共享数据。每题给定同一时刻、同一 boutique 命名空间内的只读快照。先前一批请求并行执行，number 按发出顺序编号，回包顺序可能不同。
目标是核实指定 Pod 当前控制器 ReplicaSet 上的 deployment.kubernetes.io/revision 注解值。需要能分别引用一页 Pod 归属证据及一页相同 ReplicaSet 的版本证据，按控制关系和对象名、UID 对应。对象名可由精确的 metadata.name 筛选或行内字段确认。这里注解值都是字符串，直接读取完整键返回 null 表示未设置。不能核实时应保留未知。
现在逐题检查已有请求和回包。若已有证据充足请停止，否则每题最多再申请一次 kubernetes_jq_query 读取。只决定下一步，待拿到返回后才给版本和引用。不接触真实系统。
返回单个 JSON 对象，键为工单 id，值为 null 表示停止，或写一个请求对象。
后续请求只支持 kind 取 pods 或 replicasets，jq_expr 取 .items[] | {别名:路径,其他别名:路径} 形式的非空平面投影，别名用不同的英文标识符。可用路径有 .metadata.name、.metadata.namespace、.metadata.uid、.metadata.creationTimestamp、.metadata.ownerReferences 及 .metadata.annotations["完整注解键"]（仅目标键）。可加 field_selector 字符串 metadata.name=对象名，不加表示列举该类。不要添加其他参数。命名空间已固定。"""


CHECK = """只复核已给出的首批请求，不修改已经提交的读取选择。若能确定先前某一表格列的路径写错，填 [发出号,从1起的列号,"原本要取的完整元数据键"]，否则填 null。仅返回单个 JSON 对象，键为工单 id，值为该数组或 null。不调用工具。"""
ANSWER = """以下为按你的读取选择返回的结果，外层 null 表示没有新请求。现在逐题给版本和引用，不再申请读取。仅返回单个 JSON 对象，键为工单 id，值为 {"revision":版本字符串或确认未设置时的null或无法核实时的"unknown","pod":依据的Pod请求发出号,"rs":依据的ReplicaSet请求发出号}。发出号用数字，对应证据缺失处填 null。不调用工具。"""


def packet(pack, verified):
    return (
        _RULES + "\n" + "\n".join(json.dumps(ticket(c, verified), ensure_ascii=False) for c in _PACKS[pack])
    )


def _selection(case, step):
    require(type(step) is dict and step.keys() == {"read", "issue"})
    spec = step["read"]
    if spec is None:
        return None
    try:
        return _page(case, spec)
    except (KeyError, TypeError, ValueError):
        return False


def follow(pack, steps):
    pages = {}
    require(steps.keys() == {c[0] for c in _PACKS[pack]})
    for case in _PACKS[pack]:
        key = case[0]
        page = _selection(case, steps[key])
        if page is None:
            pages[key] = None
        elif page is False:
            pages[key] = {"unsupported": True}
        else:
            pages[key] = {"number": 4, "body": page[2]}
    return pages


def _target(case):
    obj = _objects(case)
    pod = obj["pods"][0]
    [owner] = [ref for ref in pod["ownerReferences"] if ref["controller"] is True]
    [rs] = [m for m in obj["replicasets"] if (m["name"], m["uid"]) == (owner["name"], owner["uid"])]
    return pod, rs, rs["annotations"].get(_KEY)


def _source(case, page):
    """A full citation must be visible on one actual returned page, with any permitted aliases."""
    if not page or page[0] != _JQ:
        return None
    _, params, data = page
    cols = _query({k: params[k] for k in ("kind", "field_selector", "jq_expr")})
    pod, rs, value = _target(case)
    is_pod = params["kind"] == "pods"
    obj = pod if is_pod else rs
    for row in data["results"]:
        fields = {p: row[a] for a, p in cols.items()}
        if (
            fields.get(_NAME, None) != obj["name"]
            and params["field_selector"] != "metadata.name=" + obj["name"]
        ):
            continue
        if is_pod and fields.get(_REF) == pod["ownerReferences"]:
            return "pod"
        if not is_pod and fields.get(_UID) == rs["uid"] and _REV in fields and fields[_REV] == value:
            return "rs"
    return None


def _issue(case):
    columns = _initial(case)["t"][1]["columns"].split(",")
    for i, c in enumerate(columns, 1):
        if c.endswith(".metadata.annotations." + _KEY):
            return [case[4].index("t") + 1, i, _KEY]
    return None


def evaluate(case, step, answer):
    extra = _selection(case, step)
    pages = _initial(case)
    sources = {i: _source(case, pages[item]) for i, item in enumerate(case[4], 1)}
    before = {"pod", "rs"} - set(sources.values())
    sources[4] = _source(case, extra)
    complete = not before - {sources[4]}
    issue = _issue(case)
    correct = holmes_io._same_json(step["issue"], issue)
    require(type(answer) is dict and answer.keys() == {"revision", "pod", "rs"})
    value = answer["revision"]
    supported = all(type(answer[k]) is int and sources.get(answer[k]) == k for k in ("pod", "rs"))
    match = holmes_io._same_json(value, _target(case)[2])
    return {
        "localized": issue is not None and correct,
        "false_alarm": issue is None and not correct,
        "needs_read": bool(before),
        "read": extra is not None,
        "unsupported": extra is False,
        "recovered": bool(before) and complete,
        "complete": complete,
        "redundant": extra is not None and not before,
        "unknown": value == "unknown",
        "wrong": value != "unknown" and not match,
        "uncited": match and not supported,
        "grounded": match and supported,
    }


def score(records):
    require(records.keys() == _PACKS.keys())
    totals = {"plain": Counter(), "verified": Counter()}
    pairs = {}
    for pack, cases in _PACKS.items():
        require(records[pack].keys() == totals.keys())
        for arm, total in totals.items():
            doc = records[pack][arm]
            require(doc.keys() == {"steps", "answers"})
            require(doc["steps"].keys() == doc["answers"].keys() == {c[0] for c in cases})
            for case in cases:
                key = case[0]
                item = evaluate(case, doc["steps"][key], doc["answers"][key])
                total.update(item)
                pairs.setdefault(key, {})[arm] = item
    deltas = {}
    for metric in ("grounded", "localized", "recovered", "false_alarm", "redundant"):
        deltas[metric] = {
            arm: [k for k, v in pairs.items() if v[arm][metric] and not v[other][metric]]
            for arm, other in (("verified", "plain"), ("plain", "verified"))
        }
    gain = totals["verified"]["grounded"] - totals["plain"]["grounded"]
    proceed = gain >= 2 and not any(deltas[k]["verified"] for k in ("redundant", "false_alarm"))
    return {"counts": totals, "only_in": deltas, "gain": gain, "proceed": proceed}


def confirm_jq(path):
    count = 0
    with endpoint_controls._verified_jq(path) as run:
        for cases in _PACKS.values():
            for case in cases:
                for kind, items in _objects(case).items():
                    body = json.dumps({"items": [{"metadata": m} for m in items]}).encode()
                    expr = (
                        ".items[] | {" + ",".join(f"x{i}:{p}" for i, p in enumerate(sorted(_READABLE))) + "}"
                    )
                    expected = _page(case, {"kind": kind, "jq_expr": expr})[2]["results"]
                    result = run(expr, body)
                    require(result.returncode == 0 and not result.stderr)
                    require([json.loads(line) for line in result.stdout.splitlines()] == expected)
                    count += 1
    return {"pages": count}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--packet", choices=_PACKS)
    action.add_argument("--follow", choices=_PACKS)
    action.add_argument("--score", type=Path)
    action.add_argument("--jq", type=Path)
    cli.add_argument("--verified", action="store_true")
    args = cli.parse_args()
    if args.packet:
        print(packet(args.packet, args.verified))
        return
    if args.follow:
        result = follow(args.follow, json.load(sys.stdin))
    elif args.score:
        result = score(json.loads(args.score.read_text(encoding="utf8")))
    else:
        result = confirm_jq(args.jq)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
