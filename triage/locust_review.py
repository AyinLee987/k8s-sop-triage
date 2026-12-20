"""Local-only comparison of cumulative client tables and frontend cart completions."""

from __future__ import annotations

from triage import cart_followup
from triage.locust_bounds import assignments
from triage.locust_pages import summaries
from triage.log_pages import reviewed_events

_LIMIT = 12


def _group(record, trace):
    params = {}
    if not (events := reviewed_events(record, trace, params)):
        return None
    pages = {}
    carts, _, _, competitors = cart_followup._requests(record, events, params, cart_pages=pages)
    if not 2 <= len(carts) <= _LIMIT or any(
        identity[2] == cart_followup._CART for _, identity, _, _ in competitors
    ):
        return None
    pods, sessions, rows = zip(*carts.values())
    if (
        len(set(pods)) != 1
        or len(set(sessions)) != len(rows)
        or any(r.status != 500 or r.elapsed is None for r in rows)
        or max(r.time for r in rows) - min(r.time for r in rows) > 2_000_000
    ):
        return None
    # A previously seen subset must not suppress a later complete page.
    page = next((pages[i] for i in sorted(pages) if pages[i].keys() == carts.keys()), None)
    if page is None:
        return None
    ordered = sorted(page.values(), key=lambda x: x.ref["line"])
    durations = {r.ref["line"]: r.elapsed for r in ordered}
    if len(durations) != len(rows):
        return None
    ref = ordered[0].ref
    return {
        "call": ref["call"],
        "visible_from": ref["visible_from"],
        "durations": list(map(list, durations.items())),
    }


def _hypothesis(group, table):
    get, post = table["get"], table["post"]
    observed = dict(group["durations"])
    if table["total"]["failures"] != len(observed):
        return None
    try:
        limits = assignments(observed, get, post)
    except ValueError:
        return None
    # Sensitivity analysis in milliseconds, never a claim of a measured overhead.
    tests = []
    for floor in (1, 2, 3, 4, 5, 10):
        count = assignments(observed, get, post, redirect_us=floor * 1000)["median_pass"]
        tests.append([floor, count])
    limits["post_candidates"] = limits["post_candidates"][:8]
    return {
        "call": table["call"],
        "get_line": get["line"],
        "post_line": post["line"],
        "visible_from": max(table["visible_from"], group["visible_from"]),
        **limits,
        "extra_ms": tests,
    }


def inspect(record, trace):
    if not (tables := summaries(record, trace)) or len(tables) > 50:
        return None
    group = _group(record, trace)
    tests = []
    if group:
        for table in tables:
            if candidate := _hypothesis(group, table):
                tests.append(candidate)
    return {
        "report_turn": trace["turns"],
        "tables": tables,
        "group": group if tests else None,
        "tests": tests,
        "request_linked": False,
    }


def _stats(row):
    return f"{row['failures']}/{row['n']} · {row['avg']}/{row['min']}/{row['max']}/{row['med']}"


def _test_lines(note):
    group = note["group"]
    call = group["call"]
    lines = [
        "### 假设两边的失败逐笔对应",
        "",
        (
            f"前端 #{call} 同一实例可见 {len(group['durations'])} 个不同会话的 GET /cart 500，完成时刻相差不超过 2 毫秒。"
            "下列行号和服务端耗时均取自该页。"
        ),
        "",
        "、".join(f"第 {i} 行 {value} 毫秒" for i, value in group["durations"]) + "。",
        "",
        (
            "额外假设每个客户端失败恰好对应其中一笔，POST 组均为加购后跳转失败。"
            "每笔都有计时，客户端耗时覆盖对应的前端处理耗时。"
            "分别按每张表的失败数分配，再依次检查最大值、总时长和中位数。数字表示筛选后还剩多少种分法。"
        ),
        "",
        "| 客户端行号 | 全部分法 | 最大值上限 | 加上均值、极值 | 再加中位数 | 证据齐备轮次 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for t in note["tests"]:
        lines.append(
            f"| #{t['call']} 第 {t['get_line']}、{t['post_line']} 行 | {t['all']} | "
            f"{t['max_pass']} | {t['mean_pass']} | {t['median_pass']} | {t['visible_from']} |"
        )
    t = note["tests"][-1]
    lines.extend(
        [
            "",
            f"以表中最后一行的计算为例，列出最多八种仍未排除的分法。每组列出计入客户端 POST 的前端 #{call} 行号，其余归入 GET。",
            "",
        ]
    )
    for k, items in enumerate(t["post_candidates"], 1):
        lines.append(f"- 第 {k} 种为 " + "、".join(map(str, items)) + "。")
    if not t["post_candidates"]:
        lines.append("没有符合这些必要条件的分法，至少一项假设需要重查。")
    lines.extend(
        [
            "",
            "如果每笔跳转都至少多花以下时间，剩余分法将变为 "
            + "，".join(f"{ms} 毫秒时 {n} 种" for ms, n in t["extra_ms"])
            + "。",
            "",
            (
                "**不能据此认定同批请求。** 客户端可能收到直接的加购失败，前端还可能有其他访问来源。"
                "两边没有共同请求标识，以上为必要条件，不保证保留下来的每一种分法都能实际发生。"
            ),
        ]
    )
    return lines


def markdown(note):
    lines = [
        "## 压测端的加购请求究竟计了哪一段",
        "",
        (
            "Locust 按起始请求归类。按本地复现的版本，加购 POST 返回 302 后，"
            "跳转的 GET /cart 失败或变慢也会计入该 POST 行。单独访问购物车才计入 GET 行。"
            "表内的 POST 耗时不能直接用作加购写入耗时。"
        ),
        "",
        (
            "以下为可见的完整累计表，按原显示顺序列出。各接口列为失败数/总数和平均/最小/最大/中位耗时（毫秒）。"
            "总计覆盖全部 14 个请求系列。快照可能重复或来自不同运行，不可相加，也不能当作当次告警窗口的统计。"
        ),
        "",
        "| 归档调用与表格行号 | 可见轮次 | 累计失败数/总请求数（失败率） | GET /cart | POST /cart | POST /cart/checkout |",
        "|---|---:|---|---|---|---|",
    ]
    denominators = {}
    for table in note["tables"]:
        total = table["total"]
        failures, count = total["failures"], total["n"]
        # Match the order of operations in Locust 2.33.2 and the page validator.
        percent = f"{failures / count * 100:.2f}%"
        if failures:
            denominators.setdefault((failures, percent), set()).add(count)
        lines.append(
            f"| #{table['call']} 第 {table['first']}–{table['last']} 行 | {table['visible_from']} | "
            f"第 {total['line']} 行 · {failures}/{count}（{percent}） | "
            f"{_stats(table['get'])} | {_stats(table['post'])} | {_stats(table['checkout'])} |"
        )
    for (failures, percent), counts in denominators.items():
        if len(counts) > 1:
            options = "、".join(map(str, sorted(counts)))
            lines.extend(
                [
                    "",
                    (
                        f"累计失败 {failures} 次、失败率显示为 {percent} 的总计行，分母有 {options}。"
                        "仅凭失败次数和显示比例不能确定报告引用的是哪一行，请核对总请求数。"
                    ),
                ]
            )
    if note["tests"]:
        lines.extend(["", *_test_lines(note)])
    lines.extend(
        [
            "",
            (
                "**优先补查**　为同一次压测操作关联起始方法、每次跳转和前端请求标识，另记购物车成功写入及下单结果。"
                "没有这些记录时，保留两侧的独立观察，不根据耗时相近自动填写请求来源。"
            ),
            "",
        ]
    )
    return "\n".join(lines)
