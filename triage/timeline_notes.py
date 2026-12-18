"""Narrow local evidence cards for the retrospective timeline, outside the review protocol."""

from __future__ import annotations

from triage import (
    cart_rpc_review,
    cfs_review,
    count_review,
    log_coverage,
    log_filter_guard,
    log_size,
    log_stages,
    monitor_alignment,
    population,
    query_review,
    reply_review,
    review_notes,
    visible_claims,
    visible_failures,
    wording,
)

GUIDE = {
    "cfs_bound": (cfs_review.TITLE, cfs_review.ADVICE),
    "log_size": (log_size.TITLE, log_size.ADVICE),
    "cart_rpc": (cart_rpc_review.TITLE, cart_rpc_review.ADVICE),
    "empty_page": ("日志在哪一步归零", "请核对查询范围。"),
    "log_subset": ("排除依据只覆盖部分日志", "核对查询范围及其余证据。不同页可能重叠，不要合计行数。"),
    "status_field": (
        "数字 500 出现在哪个字段",
        "若要查 HTTP 500，保留其他检索词，单独核对完成行顶层的状态字段。不能据此估算错误率。",
    ),
    "count_scope": ("日志和摘要的范围不一致", "分开统计原时段与对照时段，再核对两边的过滤条件和样本。"),
    "completion_time": ("失败请求本身耗时多久", "用每笔耗时核对延迟，不能从结束时刻推断因果。"),
    "payment_series": (
        "报告中的中位数需要复算",
        "确认是否在描述所列的同一组样本，区分局部等待和用户侧下单中位数。",
    ),
    "duration_scope": (
        "日志能证明每次耗时都一样吗",
        "在同一份日志上区分请求方法和路径，按请求号去重后核对耗时分布。",
    ),
    "route_counts": (
        "路由次数取自哪一步",
        "每行都是日志计数。未确认来自同一快照，不能相减或据此计算慢请求比例。",
    ),
    "cart_redirect": (
        "加购后先访问了哪一页",
        "对照同会话的请求顺序，再核对客户端的逐笔跳转记录和分段耗时。",
    ),
    "cart_duration": (
        "加购有入口，耗时仍缺证据",
        "补查同一时段 POST /cart 的 302 完成行，区分后续页面与下单。",
    ),
    "recommendation_route": ("商品页是否调用了推荐服务", "按请求核实推荐调用和随后查询的时间。"),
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


def _attach(item, edits, code, field):
    """A note about a field is not permission to suggest a different edit to it."""
    edit = edits.get((code, field))
    if not edit:
        return item
    if code == "latency_contribution":
        if edit["calls"] != sorted(item["calls"]) or edit["visible_from"] != item["evidence_turn"]:
            return item
        item["draft_scope"] = "suffix" if edit["start"] else "field"
    item.update(suggestion=edit["replacement"], draft_field=field)
    return item


def _timing(view, edits):
    bad, good, draft = view["failed"], view["checkout"], view["draft"]
    if not draft:
        return None
    pages = good["pages"]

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
            pages[0]["call"] if len(pages) == 1 else None,
            f"{good['count']} 笔下单返回 200",
            f"单笔耗时 {elapsed(good)}。按应用计时，估计重叠 {good['overlap']} 笔，边界不确定 {good['boundary']} 笔。",
        ),
    ]
    if len(pages) > 1:
        cards[1]["sources"] = [{"call": p["call"], "count": p["count"]} for p in pages]
    item = _item(
        "completion_time",
        draft["report_turn"],
        f"第 {draft['report_turn']} 轮的报告写明对延迟贡献为零。第 {view['visible_from']} 轮已可见下列记录。"
        + ("计时重叠不能证明资源争用。" if good["overlap"] else "未发现明确的时间重叠，仍不能排除间接影响。"),
        cards,
        claim=draft["field"],
        calls=[bad["call"], *(x["call"] for x in pages)],
    )
    item["evidence_turn"] = view["visible_from"]
    return _attach(item, edits, "latency_contribution", draft["field"])


def _series(view, item, edits):
    claims = item["claims"]
    text = "、".join(
        f"{c['field']} 写为{'约 ' if c['approximate'] else ' '}{c['reported_ms']} 毫秒" for c in claims
    )
    result = _item(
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
    )
    return _attach(result, edits, "series_median", f"{item['claim']}.explains")


def _subset(view, row, edits):
    field = f"{row['claim']}.why"
    cards = []
    for page in row["pages"]:
        title = f"显示 {page['shown']} / {page['available']} 行"
        parts = [f"省略 {page['omitted']} 行。"] if page["omitted"] else []
        if page["kind"] != "omitted":
            parts.append(f"文本筛选前有 {page['before_filtering']} 行。")
        if page.get("repeat_of"):
            parts.append(f"与 #{page['repeat_of']} 相同。")
        cards.append(_card(page["call"], title, "".join(parts)))
        if comparison := page.get("comparison"):
            cards.append(
                _card(
                    comparison["call"],
                    f"另一次查询显示全部 {comparison['shown']} 行",
                    log_coverage.comparison_text(comparison),
                )
            )
    item = _item(
        "log_subset",
        view["report_turn"],
        f"第 {view['report_turn']} 轮将日志作为排除依据。这些页不能说明未展示的内容是否有错。",
        cards,
        claim=field,
    )
    item["service"] = row["service"]
    return _attach(item, edits, "log_limits", field)


def _status(row):
    labels = (
        ("timestamp", "时间戳"),
        ("request_id", "请求标识"),
        ("both", "两处都有"),
        ("duration", "耗时"),
        ("unclassified", "未归类"),
    )
    details = "、".join(f"{title} {row[k]} 行" for k, title in labels if row[k])
    return _item(
        "status_field",
        row["visible_from"],
        "当前检索词可在任意位置匹配 500。这里只比较已展示的行，没有重新查询。",
        [
            _card(
                row["call"],
                f"原结果共 {row['shown']} 行",
                f"其中可解析为 HTTP 500 的前端完成记录有 {row['http_500']} 行。",
            ),
            _card(None, f"限定状态字段后会去掉 {row['would_remove']} 行", details + "。"),
        ],
    )


def _catalog(view):
    if view.get("kind") == "product_route":
        table = view["image_table"]
        item = _item(
            "recommendation_route",
            view["claim_turn"],
            f"第 {view['claim_turn']} 轮第 {view['line']} 行根据单编号日志推断商品页很少调用推荐。"
            f"#{table['call']} 提供版本线索，第 {view['context_from']} 轮已有两页日志。源码核对发生在事后。",
            [
                _card(
                    view["frontend"]["call"],
                    f"{view['complete_http']} 笔商品页请求返回 200",
                    "同页核对请求开始、进入商品页和结束。下方仅计起止都在推荐页首末时间内的请求。",
                ),
                _card(
                    view["recommendation"]["call"],
                    f"{view['lists_seen']} 条推荐日志",
                    f"仅含一个编号的有 {view['singletons']} 条。两页缺少可核对的共同请求标识。",
                ),
            ],
            claim=view["review_related"],
            suggestion=view["correction"],
            calls=[table["call"]],
        )
        # Complete counts can exceed JavaScript's exact integer range.
        item["matching"] = []
        for i, counts in enumerate(view["views"]):
            row = dict(counts)
            n = row.pop("complete_assignments")
            row["product_ways"] = str(n) if n is not None else None
            if view["joint"]:
                extra = view["joint"][i]
                n = extra["complete_assignments"]
                row.update(
                    cart=extra["cart"], order=extra["order"], joint_ways=str(n) if n is not None else None
                )
            item["matching"].append(row)
        return item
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


def _redirect(view, edits):
    def pair(row, name):
        return " / ".join(map(str, row[name]))

    field = view["field"]
    cards = [
        _card(
            r["call"],
            f"第 {r['visible_from']} 轮可见 · 会话 {index}",
            f"商品页第 {pair(r, 'product')} 行，加购第 {pair(r, 'post')} 行（302），"
            f"查看购物车第 {pair(r, 'cart')} 行（{r['status']}）。加购完成后 {r['cart_gap_ns'] / 1_000_000:.3f} 毫秒发起查看。",
        )
        for index, r in enumerate(view["rows"], 1)
    ]
    cards.extend(
        _card(
            t["call"],
            f"第 {t['visible_from']} 轮可见 · 第 {t['line']} 行",
            f"累计 {t['n']} 笔 POST /cart，中位数 {view['median']} 毫秒。各表不能相加。",
        )
        for t in view["tables"]
    )
    issue = _item(
        "cart_redirect",
        view["report_turn"],
        f"最终报告将商品页耗时计入加购后的跳转。第 {view['visible_from']} 轮已有两组以上相反顺序和压测表。"
        "可见顺序不能证明实际跳转目标。",
        cards,
        claim=field,
    )
    return _attach(issue, edits, "cart_redirect", field)


def _counts(view):
    tables = {}
    for row in view["items"]:
        a, b = row["base"], row["three"]
        for c in row["references"]:
            if "ms" not in c:
                tables.setdefault(c["field"], []).append((row, c))
                continue
            detail = (
                f"第 {view['report_turn']} 轮的排除依据提到 {row['route']} 共 {c['n']} 次，"
                f"全部为 {c['ms']} 毫秒，且没有超过 100 毫秒的请求。"
                f"第 {row['visible_from']} 轮已能看到以下结果，请核实样本是否相同。"
            )
            yield _item(
                "duration_scope",
                view["report_turn"],
                detail,
                [
                    _card(
                        a["call"],
                        "从文本匹配到实际展示",
                        f"匹配 {a['matched']} 行，时间筛选后剩 {a['available']} 行，"
                        f"其中 {a['omitted']} 行没有展示。",
                    ),
                    _card(
                        b["call"],
                        "只检索三位数耗时",
                        f"匹配 {b['matched']} 行。按这种字段格式，100 和 999 毫秒能命中，1000 毫秒会漏掉。",
                    ),
                ],
                claim=c["field"],
                suggestion=count_review.suggestion(row),
            )
    for field, rows in tables.items():
        cards = []
        for row, c in rows:
            for key, title in (("base", "普通查询"), ("three", "三位数条件")):
                page = row[key]
                reported = c["n"] if key == "base" else c["slow"]
                cards.append(
                    _card(
                        page["call"],
                        f"{c['route']} · {title}",
                        f"报告写为 {reported} 次。查询输入 {page['total']} 行，文本匹配 {page['matched']} 行，"
                        f"时间筛选后剩 {page['available']} 行，展示 {page['shown']} 行。",
                    )
                )
        yield _item(
            "route_counts",
            view["report_turn"],
            "对照报告的次数和各次查询。数字吻合只能提供线索。路径条件可能同时匹配不同请求方法，"
            "三位数条件也会漏掉更长的耗时。",
            cards,
            claim=field,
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


def _query_issue(group):
    issues, later = group["issues"], group["later"]
    cards = []
    for row in issues:
        text = query_review.TITLES[row["category"]] + "。"
        if not row["args_valid"]:
            text += "请求参数无法解析为唯一有效的 JSON 对象。"
        cards.append({**_card(row["call"], "查询待核对", text), "query_issue": True})
    if later:
        field = "jq 表达式" if later["field"] == "jq_expr" else "表格列定义"
        cards.append(_card(later["call"], "后续对照", f"只改动 {field}，返回 {later['count']} 项。"))
        detail = f"仅 {field}参数改变，实际匹配的对象可能不同。第 {later['visible_from']} 轮才看到后续结果。"
        focus = later["visible_from"]
    else:
        detail = "外层标记为成功，查询正文另有提示。"
        focus = issues[0]["visible_from"]
    info = _item("query_compare" if later else "query_" + issues[0]["category"], focus, detail, cards)
    return {**info, "query_count": len(issues)}


def extend(raw, trace, findings, *, include_audit=False, include_queries=False):
    """Only pass locally generated labels, numbers and fixed suggestions to the offline page."""
    notes = review_notes.collect(raw, trace)
    if refused := notes["log_size"]:
        for row in refused["rows"]:
            findings.append(_item(
                "log_size", row["visible_from"], log_size.DETAIL,
                [_card(row["call"], "工具拒绝返回日志正文", log_size.observation(row))],
            ))
    if bound := notes["cfs_bound"]:
        findings.append(_item(
            "cfs_bound", bound["answer_turn"], cfs_review.detail(bound),
            [_card(bound["call"], f"第 {bound['visible_from']} 轮可见的周期计数", cfs_review.observation(bound))],
        ))
    if include_queries and notes["queries"]:
        findings.extend(_query_issue(group) for group in notes["queries"]["groups"])
    if data := notes["replies"]:
        for row in data["rows"]:
            findings.append(
                _item(
                    "tool_reply",
                    row["visible_from"],
                    reply_review.REASONS[row["reason"]],
                    [
                        _card(
                            row["call"],
                            "待核对的回包",
                            f"第 {row['turn']} 轮发出，第 {row['visible_from']} 轮可见。",
                        )
                    ],
                )
            )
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
            if warning := row.get("filter_warning"):
                issue["suggestion"] = log_filter_guard.describe(warning)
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
                if data.get("alternative_splits"):
                    f["detail"] += "其中有引号也可能分隔两条记录，合并前须核对原意。"
    plan = wording.plan(raw, trace, notes["series"], notes["coverage"], None)
    edits = {(e["code"], e["field"]): e for e in plan["edits"]} if plan else {}
    if data := notes["population"]:
        findings.append(_coverage(data))
    if notes["timing"] and (item := _timing(notes["timing"], edits)):
        findings.append(item)
    for name, build in (("cart", _cart), ("catalog", _catalog)):
        if notes[name] and (item := build(notes[name])):
            findings.append(item)
    for page in (notes["cart_rpc"] or {}).get("pages", []):
        findings.append(
            _item(
                "cart_rpc", page["visible_from"], cart_rpc_review.summary(page),
                [
                    _card(
                        page["call"],
                        "前端调用处 · v0.10.3" if item["state"] == "caller" else "调用位置待核实",
                        cart_rpc_review.description(item),
                    )
                    for item in page["groups"]
                ],
            )
        )
    if data := notes["counts"]:
        findings.extend(_counts(data))
    if data := notes["redirect"]:
        findings.append(_redirect(data, edits))
    if data := notes["series"]:
        for row in data["items"]:
            findings.append(_series(data, row, edits))
    if data := notes["assertions"]:
        for row in data["items"]:
            if row["state"] != "refuted":
                continue
            for issue in findings:
                if issue["code"] != "visible_log_conflict" or issue["claim"] != row["claim"]:
                    continue
                issue.update(
                    focus_turn=trace["turns"],
                    claim=row["claim"] + ".why",
                    detail=f"第 {row['visible_from']} 轮起可见的请求与最终日志断言冲突。请核实标记和原文是否一致。",
                    cards=[
                        _card(row["call"], visible_failures.location(row), visible_claims.statement(row) + "。")
                    ],
                )
    if data := notes["coverage"]:
        for row in data["items"]:
            if not (fact := row.get("counterexample")):
                findings.append(_subset(data, row, edits))
                continue
            field = f"{row['claim']}.why"
            for issue in findings:
                if issue["code"] != "visible_log_conflict" or issue["claim"] != row["claim"]:
                    continue
                issue.update(
                    focus_turn=data["report_turn"],
                    claim=field,
                    detail=f"第 {fact['visible_from']} 轮已有可核对的请求，第 {data['report_turn']} 轮给出排除理由。",
                    cards=[
                        _card(
                            fact["call"], visible_failures.location(fact), visible_claims.statement(fact) + "。"
                        )
                    ],
                )
                _attach(issue, edits, "visible_log_conflict", field)
    if data := notes["status"]:
        findings.extend(_status(row) for row in data["pages"])
    if include_audit and (item := _audit(raw)):
        findings.append(item)

    # These observations can be consulted after each result arrives. They
    # do not change the set of actionable findings in the blind protocol.
    return [{**row, "advice": log_stages.advice(row)} for row in (notes["stages"] or {}).get("rows", [])]
