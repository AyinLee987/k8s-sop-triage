"""Offline checks for R179–183, using the supplied evidence directory throughout.

The per-draft error labels and the two incomplete examples come from the
published manual audits. The anonymized votes do not contain draft text.
"""

from pathlib import Path

from scripts import cart_p95_score as carts
from scripts import harness_session as h
from scripts import rpc_bucket_bounds as bounds
from scripts import rpc_bucket_review_score as review
from scripts import rpc_bucket_score as author


def _buckets(raw):
    checks = bounds.source.summarize(raw)["cases"]
    rows = [
        bounds.evaluate(record, check["eligible"])
        for record, check in zip(raw, checks, strict=True)
    ]
    before, after = bounds.summarize(rows)["both_callers"]
    partial = [
        row["kind"]
        for row in rows
        if bounds.decision(row["spans"]["unknown"][1], row["n"]) != "unknown"
    ]
    if (
        bounds.GAP != 50
        or before["unknown"] != len(rows)
        or (after["yes"], after["no"]) != (5, 2)
        or partial != ["healthy", "healthy"]
    ):
        raise ValueError("recheck RPC majority bounds and unknown coverage")
    return (
        "[只看单个副本的分桶计数](HARNESS_TRANSFER.md#第一百七十九轮结果)，"
        "已验证两端覆盖时增加 50 毫秒档，能判清是否过半请求在处理外等待超过 50 毫秒的现场"
        f"从 0/{len(rows)} 到 {after['yes'] + after['no']}/{len(rows)}。"
        f"覆盖未知时只判清 {len(partial)} 场健康对照。使用已测时长重分桶，未接入实际指标。"
    )


def _final_errors(report):
    # Only the manual audit records whether an invalid example survived the
    # final edit. A correct final vote alone gives no information about this.
    labels = {
        "数字错误仍在": True,
        "仍举了不可能的配法": True,
        "后文改用新档，旧例未再出现，未主动撤回": False,
    }
    table = []
    body = report.partition("## 第一百八十轮结果\n")[2].partition("\n## ")[0]
    for line in body.splitlines():
        if line.startswith(("| 目录叠加，先核覆盖 |", "| 换汇叠加，先")):
            name, draft, _, outcome = map(str.strip, line.strip("|").split("|"))
            table.append((name, draft, labels.get(outcome)))
    if len(table) != 3 or set(table) != {
        ("换汇叠加，先核覆盖", "第三稿", True),
        ("换汇叠加，先补分桶", "第三稿", True),
        ("目录叠加，先核覆盖", "第二稿", False),
    }:
        raise ValueError("recheck final examples against the R180 manual audit")
    return sum(remaining for _, _, remaining in table)


def _drafts(folder, raw, report):
    rows = h.get(folder / author.FILE.name)
    author.validate(rows)
    keys = author.t.verify(raw)
    for row, key in zip(rows, keys, strict=True):
        if author.score(row, key)["grades"] != ["correct"] * 4:
            raise ValueError("recheck RPC choices at the time of each draft")

    # R180's manual audit, keyed by scene, order and first faulty draft.
    cited = {
        (rows[int(slot) - 1]["scene"], rows[int(slot) - 1]["first"], stage)
        for slot, stage in review.POSITIVES
    }
    if cited != {(9, "coverage", 3), (9, "bucket", 3), (8, "coverage", 2)} or any(
        (row["scene"], row["first"], citation[0]) in cited
        for row in rows
        for citation in row["citations"]
    ):
        raise ValueError("recheck audited RPC drafts and author self-references")
    # Check the cited impossibilities against the two actual histograms.
    n, c, m, s = author.t.histogram(raw[8], bounds.EXTRA)
    short = n - c[250]
    n2, c2, _, s2 = author.t.histogram(raw[7], bounds.BASE)
    if not (
        s[50] - s[100] == 31
        and m - s[250] - short == 64 < m - s[100] == 105
        and s[100] - s[250] == 14 < short == 55
        and c2[250] == 18
        and s2[100] == 4
        and n2 - s2[100] == 188
        and all(bounds.rpc.scene(i)["kind"] == "joint" for i in (8, 9))
    ):
        raise ValueError("recheck the published incompatible numerical examples")
    return (
        "[把分桶和覆盖证明分两步给 Sol](HARNESS_TRANSFER.md#第一百八十轮结果)，"
        f"{len(rows)} 条会话的 {len(rows) * 3} 次选择都符合当时证据。"
        f"但两场叠加故障中，{len(cited)} 条会话给了不成立的数字例子，首次分别在第二、三、三稿。"
        f"自查没有指出这 3 处，{_final_errors(report)} 份终稿仍有错误例子。"
    )


def _reviews(folder):
    votes = h.get(folder / review.FILE.name)
    table = review.summarize(votes)
    n = len(review.POSITIVES)
    if table.keys() != {"direct", "bins"} or any(
        result["strict"] != n or result["change"] for result in table.values()
    ):
        raise ValueError("recheck independent first-step review and conclusion changes")
    extra = [table[name]["other_flags"] for name in ("direct", "bins")]
    controls = sum(map(len, votes["direct"])) - n
    return (
        "[三条会话的首次数字错误](RPC_BUCKET_REVIEW.svg)出现在第二稿或第三稿。"
        "[让 Astra 独立盲读](HARNESS_TRANSFER.md#第一百八十一轮结果)，"
        f"直接看累计数和先展开分档都找回 {n}/{n}，原句与复算均命中。"
        f"{controls} 份对照分别另报 {extra[0]}、{extra[1]} 份。均未要求改结论。"
        "材料来自两个已知现场，尚未验证对新题的效果。"
    )


def _cart(folder, report):
    task = carts.t
    sim = task.sim
    data = h.get(folder / sim.cart.FILE.name)
    checks = sim.cart.replay(data)
    if not checks["eligible"] or sim.TARGET != 25_000_000:
        raise ValueError("recheck cart operation windows and savings target")
    windows = [
        dict(sim.window(w), max_ns=max(t["post_ns"] for t in w["rows"])) for w in data
    ]
    summary = sim.summarize(windows)
    n = len(windows)
    total = sum(len(w["rows"]) for w in data)
    wrong = sum(map(len, summary["post"].values()))
    replay = (
        "[只缩短加购能省多少](HARNESS_TRANSFER.md#第一百八十二轮结果)？"
        f"{total} 笔历史操作中，把加购耗时清零并保持每笔页面耗时不变，"
        f"{len(summary['reordered'])}/{n} 窗的全程 P95 换了对应请求。"
        f"直接拿加购 P95 估计会在 {wrong}/{n} 窗把能否节省 25 ms 判反。"
    )

    votes = h.get(folder / carts.FILE.name)
    carts.validate(votes)
    body = report.partition("## 第一百八十三轮结果\n")[2].partition("\n## ")[0]
    resolved = {"max": 0, "get": 0}
    for slot, vote in enumerate(votes, 1):
        row = windows[vote["window"] - 1]
        first = vote["first"]
        keys = [task.key(row, first, j) for j in (1, 2, 3)]
        if vote["choices"] != [*keys, keys[-1]] or vote["citations"]:
            raise ValueError("recheck cart handoff choices and self-references")
        # The two second drafts audited in R183 must still admit both outcomes.
        if slot in (2, 10) and (
            f"第 {slot} 条第二稿" not in body or first != "max" or keys[1] != "unknown"
        ):
            raise ValueError("recheck the two incomplete cart examples")
        resolved[first] += keys[1] != "unknown"
    handoff = (
        "[改用购物车交接检验](HARNESS_TRANSFER.md#第一百八十三轮结果)，"
        f"Sol {len(votes) * 3} 次选择均符合当时证据。补同批页面 P95 能判清 "
        f"{resolved['get']}/{n} 窗，补加购最大值为 {resolved['max']}/{n}。"
        "两处举例缺步骤，未找到确定的新错误，未验证复核能否迁移。"
    )
    return replay, handoff


def render(folder: Path) -> str:
    raw = h.get(folder / bounds.source.FILE.name)
    report = (folder / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
    return "\n\n".join(
        (
            _reviews(folder),
            *_cart(folder, report),
            _buckets(raw),
            _drafts(folder, raw, report),
        )
    )
