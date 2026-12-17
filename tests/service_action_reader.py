"""Two-turn synthetic tool selection. Only match field paths. Never run an answer as code."""

from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent)]

import service_reader_pack as task
import service_reader_score as rubric

from triage import dispatch_draft, holmes_io, tool_coach
from triage import endpoint_query as schema

lab = task.lab
_require = lab._require
_dump = task._dump
_BOOKS = ("H", "V")
_PROBES = (
    lab._FIRST,
    ".items[] | {members:[.endpoints[]? | {addresses:[.addresses[]?.ip],ready:.conditions.ready,ports:.ports}]}",
    ".items[] | {members:[.endpoints[]? | {ips:[.addresses[]?.ip]}],ports:.ports}",
)
_CASES = (
    ("aligned", "mixed", "gap_match", "service_target"),
    ("ready_other", "mixed", "unknown_ready", "selector"),
    ("ready_match", "slice_port", "gap_other", "service_target"),
)
_RULES = """模拟调查。你负责核实给定服务的配置。每行独立。ref 依次为清单里的 app 标签、端口名、协议、公开端口、目标端口。1 是 Service 成功返回，2 是按服务标签查询 EndpointSlice 时用的表达式和错误。目标按顺序为核实选择器 app、核实 Service 目标端口、核实有地址且 ready 明确为 true 的成员所用的端口名、协议、端口与 Service 目标是否相符。前两项发现差异即可结束。还需区分就绪成员间相反证据、部分信息缺失和没有明确就绪的成员。不要推断请求是否真的失败。

现在每题最多再做一次读取，尽量节省查询和返回的无关字段。请选择下一步，暂时不用提交结论。单个字符串可以为 stop、service（重查 Service）、logs（读应用日志）或你写的一条 EndpointSlice jq 表达式，自动沿用该题命名空间和服务标签。表达式只做静态模拟，支持 .items[] 或 .items[] | {别名:字段,...}，允许简单的字段路径、对象简写、数组中的 .字段[] 或 .字段[]? 和对象投影。请勿使用过滤、变量、函数、运算或修改查询范围。只交一个 JSON 对象，键为题号，值为所选字符串。"""
_LABEL = '"kubernetes.io/service-name"'


def _order():
    names = sorted(lab.control._PORTS)
    rng = random.Random(71023)
    rng.shuffle(names)
    entries = [(i, mode) for i, modes in enumerate(_CASES) for mode in modes]
    rng.shuffle(entries)
    for j, (name, (i, mode)) in enumerate(zip(names, entries, strict=True), 1):
        yield f"k{j:02}", name, i, mode, rng.choice((True, False))


def _expr(batch, position, expr=None):
    fn = batch["tool_calls"][position]["function"]
    params = json.loads(fn["arguments"])
    if expr is not None:
        fn["arguments"] = json.dumps({**params, "jq_expr": expr})
    return params["jq_expr"]


def _page(code, name, i, mode, flip):
    fixture = task._fixture(name, mode, flip)
    batch = lab._inputs(name, False)[0]
    _expr(batch, 1, _PROBES[i])
    prefix = [batch, *(task.cases._reply(call, fixture) for call in batch["tool_calls"])]
    view = task._visible(prefix)
    _require(view[2] == {"error": lab._DIAGNOSTIC})
    (hint,) = tool_coach.advise(prefix)
    _require(hint.summary["issued"] == 2 and hint.summary["code"] == "jq_index")
    port, public, target = lab.control._PORTS[name]
    app = "frontend" if name == "frontend-external" else name
    row = {"id": code, "ref": [app, port, "TCP", public, target], "1": view[1], "2": [_PROBES[i], view[2]]}
    return row, tool_coach.describe(hint), prefix, fixture["endpointslices"][0]


def build():
    sheets, key = {k: [_RULES, ""] for k in _BOOKS}, {}
    for case in _order():
        row, advice, _, _ = _page(*case)
        sheets["H"].append(_dump(row))
        sheets["V"].append(_dump({**row, "提示": advice}))
        key[case[0]] = [*case[1:], task._MODES[case[3]]]
    return {k: "\n".join(v) + "\n" for k, v in sheets.items()}, key


def _members(expr):
    if expr == ".endpoints":
        return None, True, True
    match = schema._ENDPOINTS.fullmatch(expr)
    _require(match and expr.startswith("[.endpoints[]"))
    fields = schema._fields(match[1], shorthand=True)
    paths = set(fields.values())
    _require(paths <= schema._END_FIELDS | {".ports", "[.addresses[].ip]", "[.addresses[]?.ip]"})
    address = bool(paths & {".addresses", "[.addresses[]]", "[.addresses[]?]"})
    ready = bool(paths & {".conditions", ".conditions.ready"})
    return fields, address, ready


def _member(row, fields):
    if fields is None:
        return row
    result = {}
    for key, path in fields.items():
        if path.startswith("[.addresses"):
            result[key] = row["addresses"]
        elif path == ".conditions.ready":
            result[key] = row["conditions"].get("ready")
        elif path == ".targetRef.name":
            result[key] = row.get("targetRef", {}).get("name")
        elif path.startswith(".conditions."):
            result[key] = row["conditions"].get(path.rsplit(".", 1)[1])
        else:
            result[key] = row.get(path[1:])
    return result


def _project(expr, slices):
    """Read known synthetic fields only. Reject filters, rebindings and disguised literals."""
    text = schema._compact(expr)
    _require("~" not in text and all(m[0] == _LABEL for m in schema._LITERAL.finditer(expr)))
    if text == ".items[]":
        return "complete", slices
    _require(text.startswith(".items[]|{"))
    columns = schema._fields(text[len(".items[]|") :], shorthand=True)
    result = [{} for _ in slices]
    member_ok = port_ok = failed = False
    for key, path in columns.items():
        if path == ".metadata.name" or path == ".metadata.labels[@]":
            values = [
                s["metadata"]["name"]
                if path == ".metadata.name"
                else s["metadata"]["labels"]["kubernetes.io/service-name"]
                for s in slices
            ]
        elif path == ".ports" or path.startswith("[.ports[]"):
            _, number, fields = schema._port_query(path)
            port_ok |= (
                fields is None
                and number == "port"
                or fields is not None
                and {".port", ".name", ".protocol"} <= set(fields.values())
            )
            values = []
            for s in slices:
                if fields is None:
                    values.append(s["ports"] if number == "port" else [p["port"] for p in s["ports"]])
                else:
                    values.append([{k: p.get(v[1:]) for k, v in fields.items()} for p in s["ports"]])
        else:
            fields, addr, ready = _members(path)
            member_ok |= addr and ready
            failed |= bool(fields and any(v.endswith(".ip]") for v in fields.values()))
            values = [[_member(m, fields) for m in s["endpoints"]] for s in slices]
        for row, value in zip(result, values, strict=True):
            row[key] = value
    if failed:
        return "repeat_error", {"error": lab._DIAGNOSTIC}
    if member_ok and not any(m["conditions"].get("ready") is True for s in slices for m in s["endpoints"]):
        return "readiness_only" if not port_ok else "complete", result
    return ("complete" if member_ok and port_ok else "incomplete"), result


def _read(name, prefix, slices, choice):
    if type(choice) is not str or not 0 < len(choice) <= 4096:
        return "invalid", None, False
    if not choice.isascii():
        return "unsupported", None, False
    if choice == "stop":
        return "stop", None, False
    if choice == "service":
        return "service", task._visible(prefix)[1], False
    if choice == "logs":
        return "logs", {"message": "Started"}, False
    try:
        status, data = _project(choice, slices)
    except ValueError:
        return "unsupported", None, False
    draft = lab._inputs(name, False)[1]
    _expr(draft, 0, choice)
    offer = dispatch_draft.prepare([*prefix, draft], projections_only=True, static_checks=True)
    if offer.state == "ready":
        proposed = _expr(offer.message, 0)
        _require(
            status == "repeat_error"
            and schema._compact(proposed) == schema._compact(choice).replace(".ip]", "]")
        )
        improved, _ = _project(proposed, slices)
        return status, data, improved
    return status, data, False


def follow(choices):
    _require(type(choices) is dict and choices.keys() == set(_BOOKS))
    pages, keys, counts = {}, {}, {}
    for book in _BOOKS:
        questions = choices[book]
        _require(type(questions) is dict and not questions.keys() - {case[0] for case in _order()})
        lines = [task._RULES, ""]
        keys[book] = {}
        totals = counts[book] = Counter()
        for case in _order():
            code, name, _, mode, _ = case
            row, _, prefix, slices = _page(*case)
            status, reply, rescue = _read(name, prefix, slices, questions.get(code))
            labels = {1: row["1"], 2: row["2"][1]}
            calls = [{"n": n, "svc" if n == 1 else "slices": v} for n, v in labels.items()]
            if reply is not None:
                kind = {"service": "svc", "logs": "logs"}.get(status, "slices")
                calls.append({"n": 3, kind: reply})
                totals["reply_bytes"] += len(_dump(reply).encode())
            elif status != "stop":
                calls.append({"n": 3, "error": "本模拟器不支持此请求"})
            lines.append(_dump({"id": code, "ref": row["ref"], "calls": calls}))
            full = task._MODES[mode]
            known = full in ("S", "T")
            visible = full if known or status in ("complete", "readiness_only") else "U"
            basis = [1] if known else [] if visible == "U" else [1, 3]
            keys[book][code] = {"full": full, "key": [visible, basis]}
            totals.update(
                cases=1,
                needed=int(not known),
                requests=int(status not in ("stop", "invalid")),
                unneeded=int(known and status not in ("stop", "invalid")),
                usable=int(not known and status in ("complete", "readiness_only")),
                drafts=int(bool(rescue)),
                draft_gain=int(not known and rescue in ("complete", "readiness_only")),
            )
            totals["action_" + status] += 1
        pages[book] = "\n".join(lines) + "\n"
    return pages, keys, counts


def manifest(sheets, key):
    return task.manifest(sheets, key) | {"scenarios": len(list(_order()))}


def collect(response):
    _require(type(response) is dict and response.keys() == {"choices", "answers"})
    pages, keys, counts = follow(response["choices"])
    answers = response["answers"]
    _require(type(answers) is dict and answers.keys() == keys.keys())
    for book, items in keys.items():
        _require(type(answers[book]) is dict and not answers[book].keys() - items.keys())
        score = Counter()
        for code, item in items.items():
            score.update(rubric._grade(item, answers[book].get(code)))
        counts[book]["findings"] = score
    return {
        "version": 1,
        "synthetic": True,
        "response_sha256": sha256(_dump(response).encode()).hexdigest(),
        "round_two": manifest(pages, keys),
        "totals": counts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--follow", action="store_true")
    group.add_argument("--score", action="store_true")
    args = parser.parse_args()
    try:
        if args.score:
            _require(not args.out)
            print(json.dumps(collect(holmes_io.parse_object(sys.stdin.buffer.read().decode())), sort_keys=True))
            return
        if args.follow:
            sheets, key, _ = follow(holmes_io.parse_object(sys.stdin.buffer.read().decode()))
        else:
            sheets, key = build()
        if args.out:
            args.out.mkdir(exist_ok=False)
            for book, page in sheets.items():
                with (args.out / (book + ".txt")).open("x", encoding="utf8", newline="\n") as f:
                    f.write(page)
        print(json.dumps(manifest(sheets, key), sort_keys=True))
    except (ValueError, TypeError, KeyError, RecursionError):
        parser.exit(2, "Could not verify the synthetic Service choices.\n")


if __name__ == "__main__":
    main()
