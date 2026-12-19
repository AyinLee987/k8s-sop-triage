"""Compare explicit report tables to visible log counts without inferring the author's source."""

from __future__ import annotations

from collections import defaultdict
from itertools import islice

from triage import cart_claim, count_review, decision_cart_counts, dispatch_review
from triage.log_time import timestamp_ns

_MAX_ROWS = 50


def _pairs(history):
    # The claim gives only a length. Count competing searches BEFORE checking
    # their replies or values, even when the second window would not match.
    groups = defaultdict(lambda: {False: [], True: []})
    for scope, label, three, _, page in decision_cart_counts._observations(history, for_table=True):
        args = dict(scope)
        window = timestamp_ns(args["end_time"]) - timestamp_ns(args["start_time"])
        groups[label, window][three].append((scope, page))
    for (label, window), rows in groups.items():
        if len(rows[False]) != 1 or len(rows[True]) != 1:
            continue
        scope, base = rows[False][0]
        other, three = rows[True][0]
        if scope == other and base and three and base["shown"] == 1:
            yield (label, window), {"route": label, "window_ns": window, "base": base, "three": three}


def _field(path, rows):
    def label(row):
        a, b = row["base"], row["three"]
        return (
            f"{row['route']}（#{a['issued']}、#{b['issued']}）"
            f"{a['matched']}/{b['matched']}，时间筛选后 {a['available']}/{b['available']} 行"
        )

    note = f"{path} 中下列各项的两个数字与时间筛选前的文本命中行数相符。每组依次为普通查询和三位数耗时查询。"
    note += "。".join(label(r) for r in rows) + "。"
    if any(row["base"]["total"] != row["three"]["total"] for row in rows):
        note += "有查询对的原始输入行数不同。"
    if not all(row["method_filtered"] for row in rows):
        note += "有查询按路径筛选，未限定请求方法。"
    note += (
        "查询与报告的窗口长度相同，具体时段与数字来源待核实。三位数耗时会漏掉 1000 毫秒及以上。"
        "请在同一份记录中按方法和实际耗时核对，不能直接把行数当请求数。"
    )
    return {"field": path, "rows": rows, "note": note}


def _compare(history, message):
    report = cart_claim._report(message)
    if report is None:
        return {"state": "not_checked", "reason": "format"}
    claims = list(islice(count_review._tables(report), _MAX_ROWS + 1))
    if len(claims) > _MAX_ROWS:
        return {"state": "not_checked", "reason": "limit"}
    candidates = dict(_pairs(history)) if claims else {}
    compared = 0
    fields = defaultdict(list)
    for claim in claims:
        key = claim["route"], claim["window_ns"]
        pair = candidates.get(key)
        if not pair or not count_review._matches(pair, claim):
            continue
        # _matches requires different base counts and both numbers at the same stage.
        # A zero numerator may be common to both. Only pre-time matches invite review.
        compared += 1
        if claim["n"] == pair["base"]["matched"]:
            fields[claim["field"]].append(
                {
                    "route": claim["route"],
                    "method_filtered": claim["route"] == "POST /cart",
                    "base": pair["base"],
                    "three": pair["three"],
                }
            )
    return {
        "state": "checked",
        "recognized": len(claims),
        "compared": compared,
        "fields": [_field(path, rows) for path, rows in fields.items()],
    }


def _review(history, message):
    """Called only on a verified answer prefix. Keep optional failures local."""
    try:
        return _compare(history, message)
    except dispatch_review._INVALID:
        return {"state": "not_checked", "reason": "unsupported"}
