"""Build a self-contained, read-only comparison for the v2 checkout experiment."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import challenge, intervention, repair, timeline, timeline_session

FIELDS = ("paid", "latest", "object", "mechanism", "evidence")
GROUPS = {
    "fixed-key": "固定查清空入参",
    "latest": "把最后一次尝试当作成功订单",
    "reference": "完整调查对照",
}
METHODS = {
    "ledger": "扣款记录",
    "activity": "购物车活动",
    "trace": "下单链路",
    "capture": "采集范围",
    "key": "清空入参",
    "retries": "异步重试",
    "submit": "提交结论",
}
CASES = {
    "healthy": "购物车已清空",
    "readded": "清空后重新加购",
    "retry_cleared": "重试后清空",
    "retry_then_readded": "重试清空后又加购",
    "missing_call": "没有发起清空调用",
    "wrong_key": "清空请求指向其他会话",
    "ack_without_effect": "清空返回成功，旧商品仍在",
    "failed_write": "清空失败，尚未恢复",
    "insufficient_evidence": "证据不足",
}
ISSUES = {
    "legacy_evidence": "旧版数据缺少必要证据，保留原答。",
    "insufficient_evidence": "可见记录不足以确认责任服务。",
    "wrong_paid_reference": "把最后一次尝试写成了成功订单。拒付不能作为成功扣款。",
    "wrong_latest_reference": "最后一次尝试与账本不符。",
    "wrong_evidence_channel": "所查内容无法补齐关键证据。",
    "duplicate_query": "重复查询耗尽了取证名额。",
    "invalid_query": "查询格式不符合协议。",
    "wrong_order": "所查订单与最后一笔成功扣款不符。",
    "wrong_scope": "查询对象与当前会话或调用不符。",
    "premature_submit": "尚未取得必需证据就提交了结论。",
    "unresolved_prerequisite": "尚缺前置证据，无法判断此步是否合理。",
    "unavailable_result": "查询结果不可用，无法归责。",
    "check_submission": "提交内容与已有证据不符。",
    None: "已有证据支持原结论。",
}
ACTIONS = {
    "keep": "保留原结论",
    "resubmit": "用已有证据改写",
    "branch": "替换查询并重放",
    "needs_replay": "缺少关键证据，保留原结论",
    "abstain": "复核弃权",
}


def _time(n):
    if type(n) is not int or n < 0:
        raise ValueError("invalid event time")
    return f"T{n}"


def _event(e):
    name = e["method"]
    if name == challenge.READ:
        detail = f"购物车 {int(e['lines'])} 行"
    elif name == challenge.ADD:
        detail = "加购"
    elif name == challenge.EMPTY:
        detail = "清空" + ("成功响应" if e["status"] == "OK" else "失败")
    else:
        raise ValueError("unknown RPC")
    return _time(e["tick"]) + "  " + detail


def _steps(task, rows, names):
    """Project only delivered observations. Never embed logs, literal identifiers or free text."""
    out = []
    for row in rows:
        req = row["request"]
        op = req.get("op") if isinstance(req, dict) else None
        label = METHODS.get(op, "无效请求") if isinstance(op, str) else "无效请求"
        data = row["reply"].get("matches", [])
        lines = []
        if op == "submit":
            service = req.get("object")
            service = service if service in ("checkoutservice", "cartservice") else "未归责"
            mechanism = req.get("mechanism")
            verdict = CASES.get(mechanism) if isinstance(mechanism, str) else None
            lines.append(service + " · " + (verdict or "无效结论"))
            for field, text in [("paid", "成功扣款"), ("latest", "最后尝试")]:
                lines.append(text + "  " + names.get(str(req.get(field)), "未匹配"))
            refs = req.get("events")
            lines.append(f"引用 {len(refs)} 项证据" if isinstance(refs, list) else "引用无效")
        elif not data:
            lines.append("查询无效" if "error" in row["reply"] else "没有匹配记录")
        elif op == "ledger":
            for r in data:
                status = "扣款成功" if r["status"] == "OK" else "拒付"
                lines.append(f"{_time(r['tick'])}  {names[r['request']]} · {status}")
        elif op == "activity":
            lines = ["保留窗口始于 " + _time(data[0]["since"]), *map(_event, data[0]["events"])]
        elif op == "trace":
            label += " · " + names.get(req["value"], "未匹配")
            lines = list(map(_event, data))
        elif op == "retries":
            lines = list(map(_event, data[0]["attempts"])) or ["投诉时未见重试"]
            if data[0].get("session"):
                lines.insert(
                    0,
                    "首次清空入参指向本会话"
                    if data[0]["session"] == task["session"]
                    else "首次清空入参指向其他会话",
                )
        elif op == "key":
            lines.append("入参指向本会话" if data[0]["session"] == task["session"] else "入参指向其他会话")
        elif op == "capture":
            lines.append("采集完整" if data[0]["capture"] == "complete" else "采集有缺口")
        out.append({"label": label, "lines": lines})
    return out


def _rows(path):
    return [json.loads(s) for s in path.read_bytes().splitlines()]


def _check(actual, expected):
    if not intervention._same(actual, expected):
        raise ValueError("inconsistent report inputs")


def _group(root, group, *, title=None):
    batch = root / "batch"
    original = group / "original"
    modes = ["closed", "fork"]
    scores = {"original": timeline.score(batch, original)}
    for mode in modes:
        path = group / mode
        comparison = repair.compare(batch, original, path, scorer=timeline.score)
        _check(challenge._read(path / "comparison.json"), comparison)
        _check(challenge._read(path / "receipt.json")["allow_branch"], mode == "fork")
        scores[mode] = timeline.score(batch, path / "attempts")
    total = scores["original"]["total"]
    if any(
        v["valid"] != total or v.get("prompt_revision") != timeline.PROMPT_REVISION for v in scores.values()
    ):
        raise ValueError("expected completed runs at the current revision")
    records = []
    for number, name in enumerate(sorted(scores["original"]["results"]), start=1):
        task, store = challenge._load_scene(batch, name)
        before = _rows(original / f"{name}.jsonl")
        traces = {"original": before}
        reports = {}
        for mode in modes:
            path = group / mode
            expected, diag = intervention.replay(
                task, before, lambda q, s=store: timeline.query(s, q), allow_branch=mode == "fork"
            )
            _check(challenge._read(path / "reviews" / f"{name}.json"), diag)
            _check(_rows(path / "attempts" / f"{name}.jsonl"), expected)
            traces[mode] = expected
            reports[mode] = diag

        names = {}
        for rows in traces.values():
            for row in rows:
                for r in row["reply"].get("matches", []):
                    if r.get("method") == challenge.CHARGE:
                        names.setdefault(r["request"], f"订单 {len(names) + 1}")
        record = {"index": number, "cutoff": _time(task["as_of"])}
        for key, rows in traces.items():
            result = scores[key]["results"][name]
            checks = {field: result[field] for field in FIELDS}
            _check(all(checks.values()), result["joint"])
            info = {"steps": _steps(task, rows, names), "pass": result["joint"], "checks": checks}
            if key in reports:
                report = reports[key]
                reason = ISSUES[report["issue"]]
                if report["issue"] == "wrong_evidence_channel":
                    # Explain using only the observed prefix, even in the closed condition.
                    replacement = intervention.next_query(task, before[: report["step"] - 1])
                    if replacement:
                        reason += "还需核对" + METHODS[replacement["op"]] + "。"
                info.update(
                    action=ACTIONS[report["state"]],
                    reason=reason,
                    step=report["step"],
                    cost=report["branch_queries"],
                )
            record[key] = info
        records.append(record)
    return {
        "title": title or GROUPS[group.name],
        "total": total,
        "passes": {k: v["joint"] for k, v in scores.items()},
        "records": records,
    }


def _authors(root, source):
    """Replay only the published decisions, checking what was shown before each step."""
    record = timeline_session._read(source)
    _check(timeline._digest(record), "b6fa6d35c9ab3cacb6440e5cf3efe949f75c5d44a2c48143222e28e47629b4f4")
    batch = root / "batch"
    names = sorted(p.name for p in (batch / "tasks").iterdir())
    _check(len(names), 15)
    with TemporaryDirectory() as tmp:
        owner = Path(tmp)
        original = owner / "original"
        for index, group in enumerate(record["groups"]):
            exchange = timeline_session.Exchange(batch, owner / str(index), names[index * 5 : index * 5 + 5])
            packet = exchange.start()
            _check(timeline._digest(packet), group["pages"][0])
            for n, actions in enumerate(group["rounds"], 1):
                packet = exchange.accept(n, actions)
                _check(timeline._digest(packet), group["pages"][n])
            exchange.finish(len(group["rounds"]), original)
            _check(group["self_review"], {key: {"decision": "keep"} for key in exchange.names})
        for mode in ("closed", "fork"):
            branch = owner / mode
            intervention.run(batch, original, branch, allow_branch=mode == "fork")
            comparison = repair.compare(batch, original, branch, scorer=timeline.score)
            repair._write(branch / "comparison.json", comparison)
        return _group(root, owner, title="自主调查 · 三个 Codex 会话")


def render(root: Path, out: Path, *, authors: Path | None = None):
    groups = [_group(root, root / key) for key in GROUPS]
    if authors:
        authors_group = _authors(root, authors)
        authors_group["authored"] = True
        groups.append(authors_group)
    data = json.dumps(groups, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    html = template.replace("<!--EVIDENCE-->", data)
    with out.open("xb") as stream:
        stream.write(html.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("demo", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--authors", type=Path, help="Saved author choices for the 20261219 demo only")
    args = parser.parse_args()
    render(args.demo, args.out, authors=args.authors)


if __name__ == "__main__":
    main()
