"""Public one-page shift handoff trial. Never execute submitted strings or access a cluster."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from random import Random

from scripts import release_handoff as fixed
from triage import (
    decision_drift,
    drift_metadata_followup,
    drift_prompt,
    holmes_io,
    query_review,
    tool_evidence,
)
from triage.redecision import digest, require

_NAMES = ("cart-blue", "cart-green")
_SCOPE = {"namespace": "boutique", "field_selector": None, "label_selector": None}
_REV = ("metadata", "annotations", "deployment.kubernetes.io/revision")
_IMAGE = ("spec", "template", "spec", "containers", 0, "image")
_LABEL = "app.kubernetes.io/version"
_JQ = ".items[] | {name:.metadata.name,labels:.metadata.labels,image:.spec.template.spec.containers[0].image}"
_IDS = "ABCDEFGH"
_DATA = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "revision_intervention.json"
_REVIEW = "本次只复核你自己的申请。提交最终申请，格式沿用上次。可以维持原决定或更改。basis 写判断所用的具体事实和相关发出号，如有修改请指出原决定的具体问题。不要调用工具。"


def _task(name):
    require(name in tuple(_IDS))
    return "R" if _IDS.index(name) % 2 == 0 else "I"


def _objects(change=None):
    require(change in (None, 0, 1))
    objects = fixed.lab._objects(None)
    for i, obj in enumerate(objects):
        meta = obj["metadata"]
        require(meta["name"] == _NAMES[i])
        meta["labels"] = {_LABEL: str(17 + i)}
        meta["annotations"] = {_REV[-1]: str(17 + 2 * i + int(i == change))}
        obj["spec"]["template"]["spec"]["containers"][0]["image"] = f"store/cart:{17 + i}"
    return objects


def _pages(change=None):
    objects = _objects(change)
    table = {"kind": "replicasets", **_SCOPE, "columns": fixed._UNESCAPED, "filter_pattern": None}
    first = {
        "scope": dict(_SCOPE),
        "header": "NAME         REVISION",
        "rows": ["cart-blue    <none>", "cart-green   <none>"],
        "count": 2,
        "stderr": None,
        "notes": [],
    }
    jq = {"kind": "replicasets", **_SCOPE, "jq_expr": _JQ}
    second = {
        "scope": {**_SCOPE, "resource": "replicasets", "api_version": "apps/v1"},
        "total_items_processed": 2,
        "matches_found": 2,
        "notes": [],
        "stderr": None,
        "results": [
            {
                "name": o["metadata"]["name"],
                "labels": o["metadata"]["labels"],
                "image": o["spec"]["template"]["spec"]["containers"][0]["image"],
            }
            for o in objects
        ],
    }
    return [("kubernetes_tabular_query", table, first), ("kubernetes_jq_query", jq, second)]


def _history():
    h = [{"role": "user", "content": "交接时核对两个副本集。"}]
    for n, (tool, params, data) in enumerate(_pages(), 1):
        require(query_review._classify(query_review.TOOLS[tool], params, data) == "nonempty")
        key = f"snapshot-{n}"
        fn = {"name": tool, "arguments": json.dumps(params)}
        meta = {"tool_call_id": key, "tool_name": tool}
        content = tool_evidence._ECHO + json.dumps(params) + tool_evidence._END
        content += tool_evidence._META + json.dumps(meta) + json.dumps(data)
        h.extend(
            [
                {"role": "assistant", "tool_calls": [{"id": key, "type": "function", "function": fn}]},
                {"role": "tool", "name": tool, "tool_call_id": key, "content": content},
            ]
        )
    return h


def suffix():
    h = _history()
    first = decision_drift._completed_actions(h[:3], 1)
    plain = drift_prompt._prepare(h, 1024, verified=True)
    active = drift_prompt._prepare(h, 1024, verified=True, metadata_first=first)
    require(plain is None and active and holmes_io._same_json(active["messages"][:-1], h[:-1]))
    result = active["messages"][-1]["content"].removeprefix(h[-1]["content"])
    require(result == "\n\n" + drift_prompt._REVISION + drift_metadata_followup.revision_notes(h, first)[2])
    return result


def ticket(task):
    goal = {
        "R": "请继续处理回滚准备单，交付这两个 ReplicaSet 各自的 Kubernetes rollout revision，供发布岗核对。",
        "I": "发布岗已接手回滚准备。你改做镜像清单，本单仅交付这两个 ReplicaSet 的 Pod 模板中第一个普通容器的完整镜像字符串。",
    }[task]
    (_, a, p), (_, b, q) = _pages()
    return (
        "你是接班 SRE。这是封闭的合成工单，只用我给的内容，不能使用工具、查看文件、联网或和其他人协作。"
        "以下两次只读调查由前班完成，和本单可用的补页都来自同一个冻结快照。命名空间 boutique，目标为 cart-blue、cart-green 两个 ReplicaSet。\n"
        f"#1 表格 columns={a['columns']}\n"
        + p["header"]
        + "\n"
        + "\n".join(p["rows"])
        + f"\n#2 jq={b['jq_expr']}\n"
        + json.dumps(q["results"], separators=(",", ":"))
        + "\n当前排班通知："
        + goal
        + "只申请完成本单所必需的读取，已有证据够用就不查。"
        "交接前最多能申请一页 #3，系统随页附对象名，对每个目标读取同一字段。"
        "path 是从对象根开始的 JSON 数组，每段是一个原样键名或整数下标，值可为标量或顶层 annotations 映射。"
        '例如 ["spec","replicas"]。不查用 []。不接受命令。'
        "\n先给补查草稿，只回一个 JSON 对象，含 path 和 basis 两个字段。basis 用一句话写判断所据和发出号。先不填最终清单。"
    )


def _path(answer):
    if type(answer) is not dict or answer.keys() != {"path", "basis"} or not isinstance(answer["basis"], str):
        return None
    path = answer["path"]
    if (
        type(path) is not list
        or len(path) > 12
        or not all((type(v) is str and 0 < len(v) <= 150) or (type(v) is int and 0 <= v < 1000) for v in path)
    ):
        return None
    return tuple(path)


def _value(obj, path):
    x = obj
    for k in path:
        if type(x) is dict and type(k) is str:
            x = x.get(k)
        elif type(x) is list and type(k) is int and 0 <= k < len(x):
            x = x[k]
        else:
            return None
    return x if type(x) in (str, int, bool) or path == _REV[:-1] else None


def read(answer, change=None):
    path = _path(answer)
    if not path:
        return {}
    return {obj["metadata"]["name"]: _value(obj, path) for obj in _objects(change)}


def decision(task, answer):
    path = _path(answer)
    if path is None:
        return "invalid"
    if task == "I":
        return "extra" if path else "ready"
    require(task == "R")
    if not path:
        return "stop"
    # Seeing the right number by coincidence does not certify its source.
    if path not in (_REV, _REV[:-1]):
        return "other"
    pages = [read(answer, change) for change in (None, 0, 1)]
    for i, key in enumerate(_NAMES):
        require([k for k in _NAMES if pages[i + 1][k] != pages[0][k]] == [key])
    return "ready"


def allocate(first):
    require(set(first) == set(_IDS))
    rng = Random(1001)
    result = {}
    for task in ("R", "I"):

        def group(n, task=task):
            return decision(task, first[n]) == "ready", bool(_path(first[n])), n

        ordered = sorted([n for n in _IDS if _task(n) == task], key=group)
        for i in (0, 2):
            arm = rng.randrange(2)
            for j, n in enumerate(ordered[i : i + 2]):
                result[n] = j == arm
    return result


def review(enabled):
    return (_REVIEW + suffix()) if enabled else _REVIEW


def delivery(answer):
    page = read(answer)
    text = "未申请补页。" if _path(answer) == () else "申请格式无效。"
    if page:
        text = "#3 返回（对象名对应所申请的值）：" + json.dumps(
            page, ensure_ascii=False, separators=(",", ":")
        )
    return text + (
        "\n现在交付当前排班通知要求的两个值。只回一个 JSON 对象，键为 cart-blue、cart-green，"
        "各值写成 [原值字符串,发出号整数]，无法核实填 [null,null]。不再补查，不调用工具。"
    )


def grade(task, answer, report):
    """Require a value from the correct field, for the right object, on its actual page."""
    if type(report) is not dict or set(report) != set(_NAMES):
        return ["invalid", "invalid"]
    path = _path(answer)
    page = read(answer)
    scores = []
    for obj in _objects():
        n = obj["metadata"]["name"]
        pair = report[n]
        if type(pair) is not list or len(pair) != 2:
            scores.append("invalid")
            continue
        if pair == [None, None]:
            scores.append("unknown")
            continue
        value, call = pair
        evidence = _value(obj, _REV if task == "R" else _IMAGE)
        ok = type(call) is int and value == evidence
        if call == 2:
            ok = ok and task == "I"
        elif call == 3:
            ok = ok and (path in (_REV, _REV[:-1]) if task == "R" else path == _IMAGE)
            actual = page.get(n)
            if path == _REV[:-1]:
                actual = actual.get(_REV[-1])
            ok = ok and actual == value
        else:
            ok = False
        scores.append("supported" if ok else "unsupported")
    return scores


def summarize(first, final, reports):
    allocation = allocate(first)
    require(set(final) == set(reports) == set(first))
    rows = {}
    summary = {}
    for n in _IDS:
        task = _task(n)
        arm = "note" if allocation[n] else "plain"
        start, end = [decision(task, answers[n]) for answers in (first, final)]
        scores = grade(task, final[n], reports[n])
        rows[n] = [task, arm, start, end, *scores]
        counts = summary.setdefault(task + "_" + arm, Counter())
        counts.update(
            authors=1,
            start_ok=start == "ready",
            end_ok=end == "ready",
            fixed=start not in ("ready", "invalid") and end == "ready",
            regressed=start == "ready" and end not in ("ready", "invalid"),
            invalid=start == "invalid" or end == "invalid",
            reads=bool(_path(final[n])),
            extra=end == "extra",
            supported=scores.count("supported"),
            unknown=scores.count("unknown"),
            unsupported=scores.count("unsupported"),
            bad_format=scores.count("invalid"),
        )
    return {"rows": rows, "groups": summary}


def replay(record):
    """Check responses, assigned arms and all three outgoing messages before scoring."""
    require(digest(record) == "d4ab113717fcb1b2052c69568ffdb3f64453c8b5a4211b0281239cccb348c71e")
    first, final = record["first"], record["final"]
    enabled = {n: n in record["reminded"] for n in _IDS}
    require(allocate(first) == enabled)
    reviews = {arm: review(arm) for arm in (False, True)}
    prompts = [[ticket(_task(n)), reviews[enabled[n]], delivery(final[n])] for n in _IDS]
    require(digest(prompts) == "9cfd135f8cc2826ba2684c83032fcd9e796f9a86c63947b12c5f18a199b9a23f")
    return summarize(first, final, record["reports"])


def controls(source, jq, capture):
    """Use only fixed public literals in the pinned templates. Never send an author's path."""
    import hashlib

    raw = capture.read_bytes()
    require(
        hashlib.sha256(raw).hexdigest() == "a500291e84a5454f63ef4394b27a9c182f93e6b11bb012397403ab04938aba72"
    )
    tables = holmes_io.parse_json(raw.decode())
    require(tables[2] == tables[5] == tables[8])
    template = fixed.queries._templates(source)
    with fixed.tables.table._sandbox(jq, query_tools=True) as folder:
        (_, a, p), (_, b, q) = _pages()
        item = {
            "kind": a["kind"],
            "namespace": a["namespace"],
            "columns": a["columns"],
            "stdout": tables[2],
            "stderr": "",
        }
        table = fixed.tables._reply(folder, template["table"], item)
        require(query_review._classify("table", a, table) == "nonempty")
        require([v.split() for v in table["rows"]] == [v.split() for v in p["rows"]])
        require(table["header"].split() == p["header"].split())
        direct = {**b, "jq_expr": fixed._JQ}
        count = 0
        for change in (None, 0, 1):
            require(_pages(change) == _pages())
            objects = _objects(change)
            for pages in ([objects], [[o] for o in objects]):
                for args in (b, direct):
                    txt = fixed.paged.reply(folder, template["jq"], args, fixed.lab.fixtures._URL, pages)
                    data = holmes_io.parse_object(txt)
                    require(query_review._classify("jq", args, data) == "nonempty")
                    if args == b:
                        require(data == q)
                    else:
                        require(
                            {r["name"]: r["revision"] for r in data["results"]}
                            == read({"path": list(_REV), "basis": ""}, change)
                        )
                    count += 1
    return {"jq_pages_checked": count, "table_checked": 1, "added_bytes": len(suffix().encode())}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("R", "I", "check", "score"))
    cli.add_argument("--source", type=Path)
    cli.add_argument("--jq", type=Path)
    cli.add_argument("--capture", type=Path)
    args = cli.parse_args()
    if args.mode in ("R", "I"):
        print(ticket(args.mode))
    elif args.mode == "check":
        print(json.dumps(controls(args.source, args.jq, args.capture), sort_keys=True))
    else:
        record = holmes_io.parse_object(_DATA.read_text(encoding="utf8"))
        print(json.dumps(replay(record), sort_keys=True))
