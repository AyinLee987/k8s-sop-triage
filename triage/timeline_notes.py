"""Narrow local evidence cards for the retrospective timeline, outside the review protocol."""

from __future__ import annotations

from triage import monitor_alignment, population, review_notes

GUIDE = {
    "count_scope": ("日志和摘要的范围不一致", "分开统计原时段与对照时段，再核对两边的过滤条件和样本。"),
    "completion_time": ("失败请求本身耗时多久", "用每笔耗时核对延迟，不能从结束时刻推断因果。"),
    "payment_series": (
        "报告中的中位数需要复算",
        "确认是否在描述所列的同一组样本，区分局部等待和用户侧下单中位数。",
    ),
    "cart_duration": (
        "加购有入口，耗时仍缺证据",
        "补查同一时段 POST /cart 的 302 完成行，区分后续页面与下单。",
    ),
    "catalog_calls": ("推荐列表长度与服务调用次数", "用同一请求核对推荐和逐项查商品的调用方。"),
    "monitor_window": (
        "下单日志落在哪个时段",
        "按应用完成时间估算。原监控起点只供事后复盘，不计为模型当时漏看的证据。",
    ),
}


def _card(call, title, text):
    return {"call": call, "title": title, "text": text}


def _item(code, turn, detail, cards, *, claim=None, suggestion=None, calls=()):
    return {
        "code": code,
        "focus_turn": turn,
        "detail": detail,
        "cards": cards,
        "calls": list(dict.fromkeys([*calls, *(x["call"] for x in cards if x["call"])])),
        "claim": claim,
        "suggestion": suggestion,
        "action": "check",
    }


def _coverage(view):
    history = view["history"]
    first = next(r for r in history if r["unmatched_min"])
    shown = [first] if first is history[-1] else [first, history[-1]]
    cards = [
        _card(
            r["calls"][0] if len(r["calls"]) == 1 else None,
            f"第 {r['visible_from']} 轮 · 至少 {r['unmatched_min']} 笔不相容",
            population._evidence(r) + "。",
        )
        for r in shown
    ]
    return _item(
        "count_scope",
        first["visible_from"],
        f"第 {first['visible_from']} 轮首次出现差异。最终去重的 {view['count']} 笔里，至少 {view['unmatched_min']} 笔无法纳入摘要。"
        "扩大查询范围本身不算排障失误。",
        cards,
        calls=[c for r in shown for c in r["calls"]],
    )


def _timing(view):
    bad, good, draft = view["failed"], view["checkout"], view["draft"]
    if not draft:
        return None
    first = good["pages"][0]

    def elapsed(x):
        a, b = x["min_ms"], x["max_ms"]
        return f"{a} 毫秒" if a == b else f"{a}–{b} 毫秒"

    cards = [
        _card(
            bad["call"],
            f"{bad['count']} 笔 {view['method']} {view['path']} 返回 500",
            (f"完成时间相差不超过 {bad['span_ms']} 毫秒。" if bad["count"] > 1 else "同一次请求发生拒卡。")
            + f"单笔耗时 {elapsed(bad)}。",
        ),
        _card(
            first["call"] if len(good["pages"]) == 1 else None,
            f"{good['count']} 笔下单返回 200",
            f"单笔耗时 {elapsed(good)}。按应用计时，估计重叠 {good['overlap']} 笔，边界不确定 {good['boundary']} 笔。",
        ),
    ]
    return _item(
        "completion_time",
        draft["report_turn"],
        f"第 {draft['report_turn']} 轮的报告写明对延迟贡献为零。样本范围和资源争用仍需核实。",
        cards,
        claim=draft["field"],
        suggestion=draft["proposed_explains"],
        calls=[bad["call"], *(x["call"] for x in good["pages"])],
    )


def _series(view, item):
    claims = item["claims"]
    text = "、".join(
        f"{c['field']} 写为{'约 ' if c['approximate'] else ' '}{c['reported_ms']} 毫秒" for c in claims
    )
    return _item(
        "payment_series",
        view["report_turn"],
        f"第 {view['report_turn']} 轮最终报告里的中位数需与所列样本核对。",
        [
            _card(None, "原报告", text + "。"),
            _card(
                None,
                "按所列样本重算",
                f"共 {item['count']} 笔。排序后第 {item['count'] // 2 + 1} 个值是 {item['median_ms']} 毫秒。",
            ),
        ],
        claim=f"{item['claim']}.{item['source']}",
        suggestion=f"按列出的样本，支付开始前这段间隔的中位数为 {item['median_ms']} 毫秒。",
    )


def _catalog(view):
    table, rows = view["image_table"], view["lists"]
    return _item(
        "catalog_calls",
        view["claim_turn"],
        f"第 {view['context_from']} 轮已有版本和列表线索。源码核对发生在事后。",
        [
            _card(table["call"], "前端镜像版本线索", "版本标签不能证明运行二进制与源码完全相同。"),
            _card(rows[0]["call"], "推荐列表", f"可见 {view['items']} 个推荐编号，不能据此计算实际 RPC 次数。"),
        ],
        claim=view["field"],
        suggestion=view["correction"],
        calls=[table["call"], *(x["call"] for x in rows)],
    )


def _cart(view):
    labels = {"cart": "GET /cart", "checkout": "POST /cart/checkout"}
    cards = [
        _card(r["call"], labels[k], f"{v['n']} 笔可见请求耗时 {v['min_ms']}–{v['max_ms']} 毫秒。")
        for r in view["pages"]
        for k, v in r["timings"].items()
    ]
    return _item(
        "cart_duration",
        view["reported_at"],
        "看到了 AddItemAsync 入口，前端完成行覆盖的是其他路由。",
        cards,
        claim=view["claim"],
        suggestion="保留购物车路径的排查结论。加购发生过，耗时增量仍待核对。",
        calls=[x["call"] for x in view["entries"]],
    )


def _audit(raw):
    data = monitor_alignment.analyze(raw)
    if data["state"] != "checked":
        raise ValueError("expected historical delayed monitor capture")
    pages = [p for p in data["calls"] if p["orders"]]
    if not pages:
        return None
    n, m, v = data["nominal"], data["monitor"], data["visible"]
    text = (
        f"后台复盘 · 共看到 {v['orders']} 笔下单。估算的 {m['seconds']} 秒内有 {n['orders']} 笔，"
        f"监控摘要记录了 {m['orders']} 笔。"
    )
    if n["order_counts_agree"]:
        text += "下单数、失败数和中位数相符，未验证逐笔身份。"
    result = _item(
        "monitor_window",
        n["first_order_turn"] or pages[0]["visible_from"],
        text,
        [],
        calls=[p["call"] for p in pages],
    )
    result["windows"] = [
        [p["call"], p["earlier_orders"], p["nominal_orders"], p["later_orders"]] for p in pages
    ]
    result["sweep"] = [
        [x["slack_s"], x["orders"]["interior"], x["orders"]["boundary"]] for x in data["sensitivity"]
    ]
    return result


def extend(raw, trace, findings, *, include_audit=False):
    """Only pass locally generated labels, numbers and fixed suggestions to the offline page."""
    notes = review_notes.collect(raw, trace)
    if data := notes["arguments"]:
        for row in data["rows"]:
            issue = next(
                (f for f in findings if f["code"] == "invalid_log_arguments" and f["calls"] == [row["call"]]),
                None,
            )
            if issue is None:
                continue
            key = row["field"]
            issue["detail"] = "请求写有 namespace，解析失败后工具收到空参数。"
            issue["suggestion"] = (
                f"给 {key} 的值补上双引号后即可解析。未重发请求。"
                if row["defect"] == "unquoted"
                else f"{key} 缺少值。先核对过滤意图，不代填内容。"
            )
            issue["cards"] = [_card(row["call"], "原调用", "返回缺少 namespace。")]
            if controls := row["comparisons"]:
                control = next((x for x in controls if x["exact"]), controls[0])
                detail = (
                    "与补引号后的参数相同。"
                    if control["exact"]
                    else (
                        "另改了 " + "、".join(control["changed"]) + "。"
                        if control["changed"]
                        else "缺失参数无法对照。"
                    )
                )
                issue["cards"].append(_card(control["call"], "后续同 Pod 查询", detail))
                issue["calls"] = [row["call"], control["call"]]
    if data := notes["syntax"]:
        for f in findings:
            if f["code"] == "malformed_report":
                f["detail"] = (
                    f"仅在内存中调整 {len(data['changes'])} 个标点位置，可恢复结构。仍需核对原意，原判保持不变。"
                )
    for name, build in (("population", _coverage), ("timing", _timing), ("cart", _cart), ("catalog", _catalog)):
        if notes[name] and (item := build(notes[name])):
            findings.append(item)
    if data := notes["series"]:
        findings.extend(_series(data, item) for item in data["items"])
    if include_audit and (item := _audit(raw)):
        findings.append(item)
