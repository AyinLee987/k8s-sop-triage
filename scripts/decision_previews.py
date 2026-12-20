"""Find the first tool draft and any separate final answer preview. Does not read grades."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_review
from triage import (
    cart_write_timing,
    catalog_answer,
    checkout_exclusions,
    currency_pair,
    currency_probe,
    decision_previews,
    locust_claim,
    restart_claim,
)

_TOOLS = {
    "caller_ports": "调用目标的切片端口",
    "table_fields": "表格列",
    "address_field": "切片地址",
    "quote_jq": "jq 参数引号",
    "quote_table": "表格参数引号",
    "quote_log": "日志参数引号",
}
_SCOPES = {"fields": "同批无其他提醒的字段草稿与答复", "all": "同批唯一工具草稿与答复", "answer": "仅答复"}


def _inspect(data, scope, *, evidence=False):
    if type(data) is list:
        data = {"messages": data}
    if type(data) is not dict or data.keys() - {"messages", "prompt"}:
        raise ValueError("invalid input")
    note = decision_previews.inspect(
        data["messages"], prompt=data.get("prompt"), scope=scope, evidence=evidence
    )
    if not note:
        raise ValueError("invalid history")
    return note


def collect(args):
    rows = []
    checks = []
    by_field = {key: [] for key in decision_previews.EVIDENCE_FIELDS}
    for label, data in dispatch_review._inputs(args):
        row = _inspect(data, args.scope, evidence=getattr(args, "evidence", False))
        if label is not None:
            row["run"] = label
        for key, entries in by_field.items():
            if check := row.pop(key, None):
                entries.append({"run": label, **check})
        if location := row.pop("scope_location", None):
            checks.append({"run": label, "hint_only": row["wording_hint_only"], **location})
        rows.append(row)
    selected = [r for r in rows if r["answer"] or r["tool"]]
    conflicts = [{"run": r.get("run"), **r["monitor_check"]} for r in rows if "monitor_check" in r]
    return {
        "version": 1,
        "scope": args.scope,
        "runs": len(rows),
        "turns": sum(r["turns"] for r in rows),
        "selected": len(selected),
        "tools": sum(bool(r["tool"]) for r in rows),
        "answers": sum(bool(r["answer"]) for r in rows),
        "both": sum(bool(r["answer"] and r["tool"]) for r in rows),
        "wording_hint_only": sum(r["wording_hint_only"] for r in rows),
        "reviews": selected,
        **({"scope_checks": checks} if checks else {}),
        **{key + "s": entries for key, entries in by_field.items() if entries},
        **({"monitor_checks": conflicts} if conflicts else {}),
    }


def _tool(row):
    if not row:
        return "—"
    text = f"第 {row['turn']} 轮，第 {row['issued']} 次调用。{_TOOLS[row['kind']]}"
    if row["sibling_notices"]:
        text += f"。同批另有 {row['sibling_notices']} 条提醒"
    return text


def _answer(row):
    if not row:
        return "—"
    text = f"第 {row['turn']} 轮。"
    if row["kind"] == "punctuation":
        info = row["detail"]
        focus = "引号" if info["kind"] == "embedded_quotes" else "结束位置"
        text += focus + "，" + "、".join(f"{p['line']} 行 {p['column']} 列" for p in info["locations"])
        if info["ambiguous_pairs"]:
            text += "。第 " + "、".join(map(str, info["ambiguous_pairs"])) + " 对引号有歧义"
        if info["trailing_markers"]:
            text += "。末尾还有协议标记"
    else:
        src = row["source"]
        lines = src["completion_lines"]
        positions = (
            f"{lines[0]} 至 {lines[-1]}"
            if len(lines) > 1 and lines[-1] - lines[0] + 1 == len(lines)
            else "、".join(map(str, lines))
        )
        error = f"错误行 {row['error_line']}，" if row["error_line"] is not None else ""
        text += (
            f"`{row['field']}` 的延迟贡献表述。第 {src['issued']} 次调用，第 {src['returned']} 个回包，"
            f"{error}完成行 {positions}"
        )
        if row["preamble_lines"]:
            text += "。另核对报告前文第 " + "、".join(map(str, row["preamble_lines"])) + " 行"
    return text


def _why(check):
    source, m = check["source"], check["measurement"]
    where = _answer({**check, "preamble_lines": []})
    lines = [
        f"### {check['run'] or '本次输入'} · " + ("只复核证据" if check["hint_only"] else "有措辞预览"),
        "",
        f"{where}。第 {source['visible_from']} 轮起可见。"
        + (f"本页另有 {source['omitted']} 行未展示。" if source["omitted"] else ""),
        "",
        (
            f"监控记录了 {m['http_5xx']} 个 5xx 和 {m['slow']} 个慢请求。"
            f"慢请求中至少 {m['slow_without_http_5xx_min']} 个没有返回 5xx。"
            f"至少 {m['slow_checkout_not_failed_min']} 笔慢下单未计为失败。两个下界可能重叠，不能相加。"
        ),
        "",
    ]
    if check.get("qualified"):
        from triage import latency_context

        return [*lines, latency_context.QUALIFIED, ""]
    if check["kind"] == "card_rejection":
        lines.append(
            "拒卡和下单 500 属于同一条请求。先核对它是否在监控样本中，再查成功下单是否也在等待支付处理名额。等待时间相近不能确定谁占用了名额。"
        )
    else:
        lines.append(
            "购物车日志出现 500，监控摘要中为零。先对齐请求起止时间、采样范围和窗口边界，再查慢请求是否曾等待同一资源。"
        )
    lines.extend(["", "现有证据不能证明故障对延迟的贡献为零，也不能据此删除次要原因。", ""])
    return lines


_WORDS = {"zero": "贡献为零", "no_effect": "无影响、无贡献或与延迟无关", "outside": "窗口外"}
_RELATIONS = {
    "selected": "待核对的同一项",
    "unnamed": "服务未明确",
    "other_service": "另一服务",
    "group": "包含同名服务的组合",
    "unresolved": "服务同名，具体资源待核对",
    "different_kind": "资源类型不同",
    "different_name": "资源名称不同",
    "same_reference": "资源引用相同，角色待核对",
}


def _mentions(markers):
    return "、".join(_WORDS[m] for m in markers)


def _positions(group, fields, relation):
    for field, markers in fields.items():
        if field == "other":
            where = (f"`{group}` 的" if group else "报告中的") + "其他字段"
        else:
            where = "`" + (f"{group}." if group else "") + field + "`"
        yield f"- {where}（{relation}）提到{_mentions(markers)}。"


def _related(label, related):
    yield f"### {label}"
    yield ""
    for row in related.get("preamble", []):
        yield f"- 前文第 {row['line']} 行提到{_mentions(row['markers'])}。"
    for item in related.get("items", []):
        relation = _RELATIONS[item["reference"]]
        if item["markers"]:
            yield from _positions(item["item"], item["markers"], relation)
        else:
            yield f"- `{item['item']}`（{relation}）仅名称相关，未发现上述表述。"
    yield from _positions("", related.get("report", {}), "报告其他部分")
    yield ""


def _interval(check):
    examples = "、".join(" + ".join(map(str, parts)) for parts in check["hypothetical_ms"])
    return (
        f"- {check['run'] or '本次输入'} 第 {check['turn']} 轮。`{check['field']}` 选择了网络。"
        f"`{check['basis']}` 的 {check['count']} 个间隔中，取中位数 {check['median_ms']} 毫秒举例。"
        f"三种假设拆分都能得到这个数，分别为 {examples} 毫秒。"
    )


def _payment(check):
    def ref(item):
        return f"发出 #{item['issued']}、返回 #{item['returned']}（第 {item['visible_from']} 轮可见）"

    old = "，".join(
        f"{ref(r)} 提早 {r['before_ns'] / 1_000_000_000:.9f}".rstrip("0").rstrip(".") + " 秒结束"
        for r in check["payments"]
    )
    return (
        f"- {check['run'] or '本次输入'} 第 {check['turn']} 轮，`{check['basis']}`。支付查询{old}。"
        f"可沿用支付查询{ref(check['template'])} 的目标和 {check['limit']} 行上限，"
        f"仅把起止时间换成下单查询{ref(check['anchor'])} 的 {check['seconds']} 秒窗口。"
        f"下单页有 {check['checkout_omitted']} 行未展示。"
    )


def _sample(sample):
    label = sample["run"] or "本次输入"
    line = (
        f"- {label} 第 {sample['turn']} 轮。`{sample['field']}` 将实测中位数写为 {sample['reported_ms']} 毫秒。"
        f"`{sample['basis']}` 列出 {sample['count']} 笔支付开始前的间隔，"
        f"排序后第 {sample['rank']} 个是 {sample['median_ms']} 毫秒。"
        f"可改为“所列 {sample['count']} 笔样本的中位数为 {sample['median_ms']} 毫秒”。"
    )
    if sample["approximate_cause"]:
        line += "原因字段另有近似值，请核对取整口径。"
    if sample["has_preamble"]:
        line += "另请核对报告前文。"
    return line


def render(report):
    scope = report["scope"]
    lines = [
        f"# 自排障复核清单 · {_SCOPES[scope]}",
        "",
        (
            f"检查了 {report['runs']} 份调查、{report['turns']} 轮，列出 {report['selected']} 份。"
            f"工具草稿 {report['tools']} 份，答复预览 {report['answers']} 份，两处都有的 {report['both']} 份。"
        ),
        "",
        "每份调查最多列一个工具位置，另查最终答复。只按原路径定位。没有预览不表示排障正确。",
        "",
    ]
    if report.get("monitor_checks"):
        lines.extend(["## 先核对监控摘要", "", "以下提示单列，不计入工具或答复预览。", ""])
        for issue in report["monitor_checks"]:
            fields = "、".join(f"`{key}`" for key in issue["fields"])
            lines.append(f"- {issue['run'] or '本次输入'}　{fields}。{issue['advice']}")
        lines.append("")
    if report["wording_hint_only"]:
        lines.extend(
            [
                f"另有 {report['wording_hint_only']} 份出现主诉提示，但无法提供措辞预览。请核对初始问题和原始证据。",
                "",
            ]
        )
    if report["reviews"]:
        lines += ["| 调查 | 首个工具位置 | 答复位置 |", "| --- | --- | --- |"]
        for row in report["reviews"]:
            lines.append(f"| {row.get('run', '本次输入')} | {_tool(row['tool'])} | {_answer(row['answer'])} |")
        lines.extend(
            ["", "编号从 1 开始，调用与回包分别计数。修改工具请求后须按新回包重新判断，不能套用原答复。"]
        )
    punctuation = [r for r in report["reviews"] if (r["answer"] or {}).get("kind") == "punctuation"]
    if punctuation:
        lines.extend(["", "## 标点读法会改变哪些字段", ""])
        for row in punctuation:
            info = row["answer"]["readings"]
            text = f"- {row.get('run', '本次输入')}　"
            if info is None:
                lines.append(text + "无法核对各读法的差异。")
                continue
            text += (
                f"有 {info['bodies']} 种读法符合正文结构。保留前后文后，"
                f"整份答复可读的有 {info['whole_answers']} 种。"
            )
            if info["varying_lists"]:
                changes = "、".join(
                    f"`{r['field']}` 为 {r['min_items']} 至 {r['max_items']} 项" for r in info["varying_lists"]
                )
                text += f"不同读法只影响以下列表，{changes}。"
            lines.append(text)
        lines.extend(["", "这里只比较已识别的标点改法。分项读法会舍去引号间的文字，须回原文核对。"])
    if report.get("scope_checks"):
        lines.extend(["", "## 哪些失败仍需核对", ""])
        for check in report["scope_checks"]:
            lines.extend(_why(check))
    related = [r for r in report["reviews"] if (r["answer"] or {}).get("related")]
    if related:
        lines.extend(
            [
                "## 改一处以后还要核对哪里",
                "",
                "措辞预览只改一个字段。下列位置仍保留原文。问句、引述和否定也可能命中，服务同名也不等于同一资源。请先核对指代和语境，不能直接判作矛盾。",
                "",
            ]
        )
        for row in related:
            lines.extend(_related(row.get("run", "本次输入"), row["answer"]["related"]))
    if report.get("sample_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 报告列出的样本能支持这个中位数吗",
                "",
                "以下复算单列，不计入上方答复预览。只核对报告列出的支付前间隔，未核实请求配对，不替换用户侧下单中位数，也不判断延迟原因。",
                "",
            ]
        )
        lines.extend(_sample(s) for s in report["sample_checks"])
        lines.append("")
    if report.get("payment_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 还要补查哪一段支付日志",
                "",
                (
                    "假定报告按 UTC 记时。草稿未执行。请先确认时区、命名空间、Pod 身份、日志保留期和读取权限。"
                    "同一时段的支付入口仍需与具体订单核对，旧页不能证明这段时间没有支付。"
                ),
                "",
            ]
        )
        lines.extend(_payment(s) for s in report["payment_checks"])
        lines.append("")
    if report.get("interval_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 这些间隔能单独证明网络延迟吗",
                "",
                (
                    "不能。先核对订单关联和两端时钟。下例依次为下游返回、下单进程内部和支付发起到接收的耗时。"
                    "数字只是假设，未测得各段用时。"
                ),
                "",
            ]
        )
        lines.extend(_interval(s) for s in report["interval_checks"])
        lines.extend(
            [
                "",
                (
                    "请补看同一笔订单收到下游结果和发起支付的两个时刻。这能分出下单进程内的时间。"
                    "其余部分还可能包含编解码与调度。请另核网络侧证据，保留其他证据和原因字段供复核。"
                ),
                "",
            ]
        )
    if report.get("catalog_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 推荐列表能说明谁查询了详情吗",
                "",
                "以下问题单列，不计入工具或答复预览。调用按发出顺序编号，回包按消息出现顺序编号。请按同一请求查证。",
                "",
            ]
        )
        for check in report["catalog_checks"]:
            header = f"- {check['run'] or '本次输入'}　第 {check['turn']} 轮。"
            lines.append(header + catalog_answer.describe(check))
        lines.append("")
    if report.get("checkout_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 下单的等待都在支付之前吗",
                "",
                "以下按排除理由复核。同一份答复可能还有其他提示，不能重复计为新调查。",
                "",
            ]
        )
        for check in report["checkout_checks"]:
            header = f"- {check['run'] or '本次输入'}　第 {check['turn']} 轮。"
            lines.append(header + checkout_exclusions.describe(check))
        lines.append("")
    if report.get("probe_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 探针是在连接阶段超时吗",
                "",
                "以下核对探针引用与应用内等待的判断。不能将事件直接配给一笔业务请求。",
                "",
            ]
        )
        for check in report["probe_checks"]:
            header = f"- {check['run'] or '本次输入'}　第 {check['turn']} 轮。"
            lines.append(header + currency_probe.describe(check))
        lines.append("")
    if report.get("currency_pair_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(["## 报告举出的首页和下单是否同时发生", ""])
        for check in report["currency_pair_checks"]:
            header = f"- {check['run'] or '本次输入'}　第 {check['turn']} 轮。"
            lines.append(header + currency_pair.describe(check))
        lines.append("")
    if report.get("restart_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(["## 重启计数覆盖了哪些容器", ""])
        for check in report["restart_checks"]:
            lines.append(f"- {check['run'] or '本次输入'}　" + restart_claim.describe(check))
        lines.append("")
    if report.get("locust_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(["## Locust 累计失败率能否算得通", ""])
        for check in report["locust_checks"]:
            lines.append(f"- {check['run'] or '本次输入'}　" + locust_claim.describe(check))
        lines.append("")
    if report.get("cart_write_checks"):
        if lines[-1]:
            lines.append("")
        lines.extend(
            [
                "## 加购耗时来自哪条完成记录",
                "",
                "加购入口、查看购物车和下单各自回答不同的问题。以下编号按发送与回包顺序分别标注。",
                "",
            ]
        )
        for check in report["cart_write_checks"]:
            header = f"- {check['run'] or '本次输入'}　第 {check['turn']} 轮。"
            lines.append(header + cart_write_timing.describe(check))
        lines.extend(
            [
                "",
                (
                    "仅限 Holmes 27c623e 的 Python 工具和前端单行平铺 JSON。"
                    "可用 `python -B -I -S triage/cart_write_filter.py` 生成筛选字段，不发查询。"
                    "先核对前端目标、时段、显示上限及是否可取消原排除条件。"
                    "按返回行的顶层字段核实方法、路径、完成状态和耗时，失败单列。空页无法证明没有加购。"
                ),
                "",
            ]
        )
    return "\n".join(lines)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    selection = cli.add_mutually_exclusive_group(required=True)
    selection.add_argument("--stdin", action="store_true", help="UTF-8 message array or messages/prompt object")
    selection.add_argument("--learn", action="store_true", help="24 local FL histories only")
    selection.add_argument("--run", metavar="FL04-r3", help="one local FL history")
    cli.add_argument("--scope", choices=decision_previews.SCOPES, default="fields")
    cli.add_argument(
        "--evidence",
        action="store_true",
        help="include scope evidence, related wording, sample, window, attribution, recommendation, checkout, probe, HTTP pair, restart and cart write checks",
    )
    cli.add_argument("--json", action="store_true")
    cli.set_defaults(answer_context=True)
    args = cli.parse_args(argv)
    try:
        report = collect(args)
        result = json.dumps(report, sort_keys=True, allow_nan=False) if args.json else render(report)
        sys.stdout.buffer.write((result + "\n").encode("utf8"))
    except Exception:  # noqa: BLE001 - no partial review, messages, paths or private exceptions
        cli.exit(2, "Could not verify original review locations.\n")


if __name__ == "__main__":
    main()
