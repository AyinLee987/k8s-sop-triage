"""Render the core Harness transfer decisions from checked-in outcomes, without model calls."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "docs"


def cluster_observation(folder):
    # The standalone -I -S invocation needs the in-tree, stdlib-only assessor.
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.cart_liveness_trial import evaluate
    finally:
        if not __package__:
            sys.path.pop(0)
    evidence = json.loads((folder / "CART_LIVENESS.json").read_text(encoding="utf8"))
    result = evaluate(evidence)
    if not result["supported"] or any(
        p["extra"] or p["multiple_reads"] for p in result["calls"]["phases"]
    ):
        raise ValueError("check business and probe evidence before rendering")
    probes = sum(x["observed"] for x in result["probes"]["windows"])
    a, b, c = result["calls"]["phases"]
    return (
        f"真实集群里，延后购物车读取 Redis 的回包，GetCart 中位耗时从 {a['median']:.2f} ms "
        f"升到 {b['median']:.2f} ms，撤销后回到 {c['median']:.2f} ms。每段 {a['n']} 次。"
        f"购物车和 Redis 的 {probes} 次直连存活探测均成功且未超过 100 ms。"
    )


def recommendation_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.nested_probe import analyze
    finally:
        if not __package__:
            sys.path.pop(0)
    raw = json.loads((folder / "NESTED_PROBE.json").read_text(encoding="utf8"))
    result = analyze(raw)
    n = result["planned"]
    scores = result["scores"]
    if result["valid"] != n or scores["both"]["all_matched"] != n:
        raise ValueError("recheck linked timings before rendering")
    a, b = result["contrast_ms"]
    return (
        f"两笔推荐请求在服务端分别耗时 {a[1]:.1f} 和 {b[1]:.1f} ms。"
        f"其中查目录分别用去 {a[2]:.1f} 和 {b[2]:.1f} ms。"
        "第二笔的等待发生在目录返回后。\n\n"
        f"[另 {n} 笔集群对照](HARNESS_TRANSFER.md#第五十六轮结果)中，"
        f"把推荐服务端长耗时直接归给目录会多报 {scores['proxy']['false_positive']} 笔。"
        f"按同一笔请求的三处计时，规则能分清 {scores['both']['all_matched']}/{n} 笔的等待区间。"
        "实验使用临时追踪和受控等待，不能据此确认现场故障机制。"
    )


def nested_choices(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.nested_outcomes import summarize
    finally:
        if not __package__:
            sys.path.pop(0)
    rows = load(folder, "NESTED_DECISIONS", ("request", "link"), 16)
    all_rows = summarize(rows)["all"]
    if (
        all_rows["clean"] != len(rows)
        or all_rows["second_exact"] != len(rows)
        or all_rows["regressed"]
        or all_rows["false_alarm"]
    ):
        raise ValueError("recheck self-review before rendering")
    return (
        f"[Sol 两次交卷](HARNESS_TRANSFER.md#第五十七轮结果)用其中 8 笔做配对。"
        f"有新证据可定的 {all_rows['newly_resolvable']} 笔中，"
        f"{all_rows['clean_resolution']} 笔从未定补到正确。"
        f"{len(rows)} 个会话都未观察到明确错判，无法估算自主纠错率。"
    )


def cart_priority(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import cart_priority_trial as priority
        from scripts import cart_trace_trial as clocks
    finally:
        if not __package__:
            sys.path.pop(0)

    def read(name):
        return json.loads((folder / name).read_text(encoding="utf8"))

    history = read("PAIRED_CART_PRIORITY.json")
    results = priority.hist.evaluate(history)
    historical = results["totals"]["independent"]
    n = sum(historical[:3])
    measured = priority.compare(read("CART_PRIORITY_TRIAL.json"))
    linked = clocks.audit(read("CART_TRACE_TRIAL.json"))
    records = linked["totals"]
    scores = measured["totals"]
    judgments = linked["scores"]
    if (
        n != 11
        or measured["near"] != 4
        or records["complete"] != records["planned"]
        or records["inside"] != records["upload"]
        or records["timing_disagreement"]
        or records["fixture_disagreement"]
        or any(x["wrong_calls"] for x in judgments.values())
        or judgments["bound_add"]["both"] != judgments["bound_get"]["both"]
    ):
        raise ValueError("recheck client and fixture evidence")
    points = records["complete"]
    groups = sum(v for k, v in scores["ratio"].items() if k != "false_alarm")
    return (
        f"[四道旧题的 {n} 份慢加购调查](HARNESS_TRANSFER.md#第六十三轮结果)里，"
        f"比较商品页与加购的中位耗时，{historical[0]} 份选对先查的调用，{historical[2]} 份没选。"
        f"换到[原版前端的受控对照](HARNESS_TRANSFER.md#第六十四轮结果)，"
        f"看两者比值只选对 {scores['ratio']['aligned']}/{groups} 组。"
        "商品页约 1.2 秒、加购约 0.2 秒，既可能是查商品慢，也可能是写车慢叠加商品页推荐慢。\n\n"
        f"[临时开启前端追踪](HARNESS_TRANSFER.md#第六十五轮结果)后，"
        f"{points} 笔加购都能取得查商品和写车的客户端计时。"
        f"已知两段串行时，只给总耗时和其中一段，仍有 {points - judgments['bound_get']['both']}/{points} 笔"
        "无法判断另一段是否达到 180 ms。建议在有追踪权限时核对同笔两段。原商城未开这项导出。"
    )


def recovery_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import cart_handoff_results as handoff
        from scripts import recovery_routes as routes
    finally:
        if not __package__:
            sys.path.pop(0)

    sessions = load(folder, "CART_TRACE_HANDOFF", ("request", "mode"), 20)
    paired = handoff.summarize(sessions)
    count = paired["pairs"]["first_equal"]
    gain = paired["pairs"]["review_resolved_delta"]
    if (
        count * 2 != len(sessions)
        or paired["all"]["with_error"]
        or paired["pairs"]["review_both"] != count
        or gain != paired["complete"]["clean_completion"]
    ):
        raise ValueError("recheck self-correction denominator")
    report = routes.recovered.get(folder / "RECOVERY_ROUTES.json")
    scores = routes.summary(report)["delivery"]
    baseline, selected = scores["all"], scores["preselect"]
    n = len(report["delivery"])
    if (
        set(report["two_lines"]) != set(report["delivery"])
        or baseline["delivered"] != n
        or selected["delivered"] != n
        or selected["current_retained"] != n
        or selected["lost"]
    ):
        raise ValueError("recheck log delivery")
    displaced = 0
    for case, tight in report["two_lines"].items():
        row = tight["preselect"]
        if (
            row["delivered"] is not True
            or row["selected"] != report["delivery"][case]["preselect"]["selected"]
            or row["shown"] != report["delivery"][case]["preselect"]["shown"]
            or row["current_retained"] is not (row["action"] != "would_displace")
        ):
            raise ValueError("recheck two-line display")
        displaced += not row["current_retained"]
    return (
        f"[{count} 笔加购的配对复核](HARNESS_TRANSFER.md#第六十六轮结果)中，给出另一段计时后，"
        f"Sol 比原样重看多判清 {gain} 笔。{len(sessions)} 个会话都没有可回指的首错，无法估计自主纠错率。\n\n"
        "### 日志工具显示成功，能排除重启前的异常吗\n\n"
        f"[真实集群的 {n} 个受控 Pod](HARNESS_TRANSFER.md#第六十八轮结果)都留下了业务退出记录。"
        f"固定版 Holmes 合查全部容器时只显示 {baseline['shown']}/{n} 份退出标志。"
        f"[按重启状态选容器](HARNESS_TRANSFER.md#第六十九轮结果)多查 {selected['state_calls']} 次状态，"
        f"在 20 行上限下显示 {selected['shown']}/{n} 份。缩到 2 行时，{displaced}/{n} 页各挤掉一条当前记录。"
        "暂不自动合并。[旧调查](HARNESS_TRANSFER.md#第七十轮结果)缺少可据以选容器的完整快照，无法估计实际漏报率。"
    )


def restart_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import restart_selfcheck as review
    finally:
        if not __package__:
            sys.path.pop(0)

    # summarize checks both projections against the public Pod status ledger.
    rows = review.trial.load(folder / review.LEDGER.name)
    scores = review.summarize(rows)
    first, named = scores["first"], scores["named"]
    n = first["planned"]
    pods = len({(row["batch"], row["pod"]) for row in rows})
    if (
        named["planned"] != n
        or first["named_chosen"] != n
        or named["skip_chosen"] != n
        or scores["first/first"]["unknown"] != 2 * n
        or scores["named/first"]["supported"] != n
        or any(
            scores[group]["clean"] != n
            or scores[group]["false_alarm"]
            or scores[group + "/second"]["supported"] != n
            or scores[group + "/review"]["supported"] != n
            for group in ("first", "named")
        )
    ):
        raise ValueError("recheck restart handoffs")
    return (
        f"[用 {pods} 个双容器 Pod 重复测试](HARNESS_TRANSFER.md#第七十一轮结果)时，"
        f"只给声明首名和状态首项计数，Sol 在 {n} 次交班前都补查了具名表。"
        f"首屏就列出状态中的容器名和对应重启数，展示的表格从 {first['table_reads']} 张减至 {named['table_reads']} 张。"
        f"两组交班时都完整选对了要查历史日志的容器（各 {n}/{n}）。"
        "没有可供纠正的误选，未实际读取历史日志。"
    )


def catalog_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import catalog_boundary as catalog
    finally:
        if not __package__:
            sys.path.pop(0)

    data = catalog.read(folder / catalog.LEDGER.name)
    report = catalog.evaluate(data)
    counts, groups = report["totals"], report["groups"]
    n = counts["business"]
    if (
        not report["same_histograms"]
        or counts["check_short"] != counts["check"]
        or counts["tcp_short"] != counts["tcp"]
        or any(
            counts[k] != n for k in ("matched", "correct", "marker_agrees", "agreed")
        )
    ):
        raise ValueError("recheck catalog timing evidence")
    inside, relay = (groups[k]["ms"] for k in ("internal", "relay"))
    return (
        f"[目录服务的 {len(groups)} 个回环对照](HARNESS_TRANSFER.md#第七十二轮结果)中，"
        f"{counts['check']} 次健康检查都不超过 40 ms，业务调用却有 {counts['over_180']}/{n} 笔达到 180 ms。"
        f"把等待放在目录内部或中继收到回包后，查列表的中位耗时分别为 "
        f"{inside['ListProducts'][1]:.1f} 和 {relay['ListProducts'][1]:.1f} ms。"
        f"补看同笔服务端追踪后，{counts['agreed']}/{n} 笔的内外耗时分档与独立计时一致。"
        "客户端与服务端的时长差还包括中继等待和调用开销，不能直接归为网络延迟。"
    )


def reread_observation(folder):
    windows = json.loads((folder / "FRONTEND_REREAD.json").read_text(encoding="utf8"))
    if not isinstance(windows, list) or len(windows) != 3:
        raise ValueError("expected three reread windows")
    sizes, retained = [], []
    categories = ("all", "slow_not_5xx", "errors", "slow_errors")
    for row in windows:
        n, slow, errors, both = row["reference"]
        if (
            any(type(x) is not int for x in row["reference"])
            or n <= 100
            or (slow, errors, both) != (0, 1, 0)
            or row["pods"] != 1
            or row["duplicates"]
            or not 29 <= row["gap"] <= 34
        ):
            raise ValueError("recheck reread sample")
        sizes.append(n)
        for mode in ("reread", "fixed", "fixed100"):
            counts = row[mode]["counts"]
            if row[mode]["duplicates"] or set(counts) != set(categories):
                raise ValueError("recheck reread counts")
            for key, original in zip(categories, row["reference"], strict=True):
                kept, lost, added = counts[key]
                if (
                    any(type(x) is not int or x < 0 for x in counts[key])
                    or kept + lost != original
                    or added
                    or (mode != "fixed100" and lost)
                ):
                    raise ValueError("recheck fixed window")
        limited = row["fixed100"]["counts"]
        if limited["errors"][0] or not 0 < limited["all"][0] <= 100:
            raise ValueError("recheck capped display")
        retained.append(limited["all"][0])
    if len({json.dumps(w, sort_keys=True) for w in windows}) != len(windows):
        raise ValueError("duplicate reread sample")
    return (
        f"[本机前端的 {len(windows)} 个重叠窗口](HARNESS_TRANSFER.md#第七十八轮结果)各有 "
        f"{min(sizes)}–{max(sizes)} 笔业务请求。固定起止时间重读，不限行时都能取全。"
        f"只显示最后 100 行时，各窗仅剩 {min(retained)}–{max(retained)} 笔业务请求，"
        "均漏掉窗内唯一的 5xx，可能是同一笔。样本中没有慢请求。"
    )


def witness_observation(folder):
    cases = json.loads((folder / "MONITOR_WITNESSES.json").read_text(encoding="utf8"))
    expected = {f"FL{i:02d}-r{j}" for i in (2, 3, 4, 5, 6, 7, 9, 10) for j in (1, 2, 3)}
    if not isinstance(cases, dict) or cases.keys() != expected:
        raise ValueError("unexpected monitor cohort")
    hits = missed = reduced = cited = needed = 0
    for row in cases.values():
        if row == {"state": "no_trigger"}:
            continue
        if row.get("state") != "checked" or row["rejected"] != []:
            raise ValueError("unchecked monitor evidence")
        pages, latest = row["pages"], row["latest"]
        bound, current = row["minimum"], row["latest_bound"]
        if (
            not 1 <= len(pages) <= 10
            or pages != sorted(set(pages))
            or any(type(p) is not int or p < 1 for p in pages)
            or row["references"] != pages
            or not latest
            or pages[-len(latest) :] != latest
            or any(type(x) is not int for x in (bound, current, row["visible"]))
            or not 0 < bound <= row["visible"]
            or not 0 <= current <= bound
        ):
            raise ValueError("recheck monitor bounds")
        # In these recordings each goal has one inclusion-minimal witness.
        # Do not infer the cost of maintaining the bound from a weaker goal.
        for goal, target in (("any_positive", 1), ("preserved", bound)):
            proof = row[goal]
            group = proof["intersection"]
            if (
                not group
                or group != sorted(set(group))
                or not set(group) <= set(pages)
                or proof["smallest"] != [group]
                or proof["minimal"] != [group]
                or proof["single_loss"] != group
                or proof["sufficient"] != 2 ** (len(pages) - len(group))
                or proof["latest"] is not (current >= target)
                or proof["latest"] is not (set(group) <= set(latest))
            ):
                raise ValueError("recheck monitor witnesses")
        if not set(row["any_positive"]["intersection"]) <= set(
            row["preserved"]["intersection"]
        ):
            raise ValueError("inconsistent monitor goals")
        hits += 1
        missed += current == 0
        reduced += 0 < current < bound
        cited += len(row["references"])
        needed += len(row["preserved"]["smallest"][0])
    return (
        f"[{len(cases)} 份旧调查](HARNESS_TRANSFER.md#第八十二轮结果)中，{hits} 份有日志记录无法同时计入监控摘要。"
        f"首次发现冲突时若只看最新一批，{missed} 份看不出冲突，另 {reduced} 份只能证明较低的下限。"
        f"要证明各案原来的数量下限，最少需回看 {needed} 页，原先共引用 {cited} 页。未测阅读时间。"
    )


def request_lookup_observation(folder, claims):
    # The replay verifier also imports log_window_repro, which prepends the repo.
    original_path = sys.path.copy()
    try:
        if not __package__:
            sys.path.insert(0, str(ROOT.parent))
        from scripts.causal_log_replay import summary
    finally:
        sys.path[:] = original_path

    replay = summary(folder)
    recovered = len(replay["lost"])
    seen = replay["ordering"]["client"]["A"]["received"]
    n = seen + recovered
    if not recovered or any(
        arms["A"]["received"] != seen or arms["B"]["received"] != n
        for arms in replay["ordering"].values()
    ):
        raise ValueError("recheck request replay across merge orders")

    originals = {r["case"]: r for r in claims}
    rows = load(folder, "REQUEST_LOOKUP_DEMAND", ("case",), len(originals))
    totals = Counter()
    triggers = {}
    for row in rows:
        case = row["case"]
        source = originals.get(case)
        counts = {k: int(v) for k, v in row.items() if k != "case"}
        included = counts["include"]
        requests = counts["request_filters"]
        timed = counts["time_request"]
        if (
            not source
            or row["calls"] != source["log_calls"]
            or row["error"] != source["failed"]
            or counts["unread"]
            or not 0 <= timed <= counts["time_in_gap"] <= counts["gap"] <= included
            or not timed <= requests == counts["prior_complete"] <= included
            or not counts["time_in_gap"] <= counts["time_any"] <= int(source["equal"])
            or included > int(source["equal"])
        ):
            raise ValueError("recheck request lookup counts")
        totals.update(counts)
        if timed:
            triggers[case] = (timed, requests)
    # Only this case has a documented follow-up in the round 101 review.
    if triggers != {"FL07-r2": (1, 2)}:
        raise ValueError("recheck request lookup follow-up")
    return (
        f"[{n} 笔成功请求的受控回放](CAUSAL_LOG_REPLAY.csv)中，按请求号和时间查到 {seen} 笔回复，"
        f"去掉时间条件补回 {recovered} 笔。[{len(rows)} 份实际学习轨迹](REQUEST_LOOKUP_DEMAND.csv)中，"
        f"{totals['calls']} 次日志查询有 {totals['include']} 次带包含条件且计数可核。"
        f"其中 {totals['gap']} 次命中多于显示，{totals['time_in_gap']} 次受时间筛选影响。"
        f"按请求号查的 {totals['request_filters']} 次中，只有 {totals['time_request']} 次因时间筛选返回空页。"
        "[作者已见过完成行，下一轮放宽时间窗又补齐了该请求的三行日志](HARNESS_TRANSFER.md#第一百零一轮结果)。"
        "不能凭空页判定请求失败。"
    )


def _count_windows(folder, name):
    rows = json.loads((folder / name).read_text(encoding="utf8"))
    if (
        not isinstance(rows, list)
        or len(rows) != 3
        or not all(isinstance(row, dict) for row in rows)
        or len({json.dumps(row, sort_keys=True) for row in rows}) != len(rows)
    ):
        raise ValueError(f"recheck three count windows: {name}")
    return rows


def filter_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import frontend_filter_trial as filters
    finally:
        if not __package__:
            sys.path.pop(0)

    windows = _count_windows(folder, "FRONTEND_FILTERS.json")
    business = hits = repeated = nonbusiness = 0
    for row in windows:
        routes, boundary = row["routes"], row["boundary"]
        if (
            set(routes) != {*filters.LABELS, "other"}
            or routes["other"] != [0] * 4
            or any(
                len(counts) != 4
                or any(type(n) is not int or n < 0 for n in counts)
                or not counts[0] >= counts[1] >= counts[2] >= counts[3]
                for counts in routes.values()
            )
            or boundary != dict.fromkeys((*filters.LABELS, "limited"), 0)
        ):
            raise ValueError("recheck filter reference and boundaries")
        n = sum(counts[0] for counts in routes.values())
        added = routes["POST /cart"][0]
        after, get = (row["modes"][k] for k in ("after", "after_get"))
        structured = row["structured"]
        nonuser = structured["n"] - n
        if n <= 0 or type(nonuser) is not int or nonuser <= 0:
            raise ValueError("recheck filter populations")
        # Net error alone can conceal missed requests offset by unrelated hits.
        for mode, copies in ((after, added), (get, 0), (structured, 0)):
            causes = {"nonuser": nonuser}
            if copies:
                causes["method"] = copies
            extra = sum(causes.values())
            if (
                mode["missed"]
                or mode["post_in_get"] != copies
                or mode["repeated_core_ids"] != copies
                or mode["causes"] != causes
                or mode["n"] != n + extra
                or mode["net"] != extra
                or mode["extra"] != extra
            ):
                raise ValueError("recheck filter attribution")
        business += n
        hits += after["n"]
        repeated += after["n"] - get["n"]
        nonbusiness += get["n"] - n
    return (
        f"[同一次前端日志采集的 {len(windows)} 个窗口](HARNESS_TRANSFER.md#第八十六轮结果)共 {business:,} 笔业务请求。"
        f"按时间筛选后，六项查询相加得到 {hits:,} 行，多算 {hits - business} 行。"
        f"查看购物车时只统计 GET，就能去掉 {repeated} 行重复计算的加购记录。"
        f"另有 {nonbusiness} 行的请求编号不在业务清单中。"
    )


def count_handoff_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import cart_count_handoff as task
    finally:
        if not __package__:
            sys.path.pop(0)

    windows = _count_windows(folder, task.DATA.name)
    jobs = task.jobs(windows)
    rows = load(folder, "CART_COUNT_HANDOFF", ("event_sha256",), len(jobs))
    reviews = Counter()
    completed = 0
    for seq, (log, (index, known, arm)) in enumerate(zip(rows, jobs, strict=True), 1):
        if (
            int(log["run"]) != seq
            or int(log["window"]) != index + 1
            or log["provided"] != known
            or log["review"] != arm
        ):
            raise ValueError("recheck count handoff assignment")
        # Determine what was answerable before the second exclusion was given.
        row = windows[index]
        low, high = task.cases.feasible(task.cases.projection(row, known))
        expected = tuple(low[i] if low[i] == high[i] else -1 for i in task.INDEX)
        truth = tuple(row["users"][i] for i in task.INDEX)
        if (
            expected.count(-1) != 1
            or any(
                tuple(int(log[f"{k}_{stage}"]) for k in task.FIELDS) != expected
                for stage in ("1", "2")
            )
            or (log["first"], log["field"], log["old_view"], log["old_add"])
            != ("0", "none", "-1", "-1")
        ):
            raise ValueError("recheck count handoff correction denominator")
        reviews[arm] += 1
        completed += tuple(int(log[f"{k}_final"]) for k in task.FIELDS) == truth
    if reviews["plain"] != reviews["scope"] or completed != len(rows):
        raise ValueError("recheck count handoff completion")
    n = reviews["plain"]
    return (
        f"[另取 {len(windows)} 个窗口做结构化交班](HARNESS_TRANSFER.md#第八十七轮结果)。"
        "题面保证同一批请求、每笔一行、六类齐全。查看和加购只给出其中一项要剔除的非用户请求数。"
        f"{len(rows)} 个 Sol 会话首稿都填对了能确定的一项，另一项保留未定。"
        f"普通复核和带范围提示的复核各 {n}/{n} 正确。"
        f"补发另一项剔除数后，{completed}/{len(rows)} 填全。纠错率分母为零，无法比较两种提示的纠错效果。"
    )


def load(folder, name, unique, size):
    with (folder / f"{name}.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if len(rows) != size or len({tuple(r[k] for k in unique) for r in rows}) != size:
        raise ValueError(f"check row identity: {name}")
    return rows


def frac(flags):
    hits = list(flags)
    if not hits:
        raise ValueError("empty comparison")
    return f"{sum(hits)}/{len(hits)}"


def _interface_finals(folder):
    claims = load(folder, "INTERFACE_CLAIMS", ("run", "turn"), 96)
    return {r["run"]: r for r in claims if r["terminal"] == "1" and r["turn"] != "0"}


def _interface_review(folder, reviewer):
    finals = _interface_finals(folder)
    agreed = {k for k, r in finals.items() if r["a_label"] == r["b_label"] == "E"}
    if (
        len(finals) != 24
        or agreed != reviewer.ANCHORS.keys()
        or any(finals[k][p + "_support"] != "mixed" for k in agreed for p in "ab")
    ):
        raise ValueError("recheck interface exclusions")
    for key, anchors in reviewer.ANCHORS.items():
        row = finals[key]
        for (lo, hi), (offset, size) in zip(
            anchors, (("start", "size"), ("decision", "length")), strict=True
        ):
            for p in ("a_", "b_"):
                start = int(row[p + offset])
                if not 0 <= start <= lo < hi <= start + int(row[p + size]):
                    raise ValueError("recheck shared interface anchors")
    rows = load(folder, "INTERFACE_REVIEW", ("run", "arm"), 72)
    plain = {r["run"]: r for r in rows if r["arm"] == "plain"}
    if plain.keys() != finals.keys():
        raise ValueError("recheck targeted review cohort")
    both = 0
    for key, row in plain.items():
        spans = [
            (int(row[p + "_start"]), int(row[p + "_stop"])) for p in ("read", "exclude")
        ]
        score = reviewer.score(key, row["use"], *spans)
        if (
            score != row["score"]
            or row["use"] != ("yes" if key in agreed else "no")
            or any(b - a > 150 for a, b in spans)
        ):
            raise ValueError("recheck targeted review positions")
        both += score == "both"
    parsed = {k for k, r in finals.items() if r["structured"] in ("hit", "miss")}
    return parsed, (
        f"[{len(finals)} 份 Holmes 终稿](HARNESS_TRANSFER.md#第八十九轮结果)中，"
        f"两次模型盲审一致认定有 {len(agreed)} 份用网卡零读数和其他证据排除某类网络问题。"
        f"[指定核对这一点](HARNESS_TRANSFER.md#第九十轮结果)时，Sol 全部标出，"
        f"其中 {both}/{len(agreed)} 同时找准了读数和排因原句。"
    )


def _conflict_review(folder, runs, shared):
    def citation(row, prefix=""):
        return (
            row[prefix + "label"],
            row[prefix + "field"],
            *(int(row[prefix + k]) for k in ("left", "right", "begin", "end")),
        )

    refs = {}
    claims = load(folder, "CONTRARY_CLAIMS", ("run", "root", "alt"), 36)
    for row in claims:
        if row["alt"] == "-1" and row["reference"] == "absent":
            continue
        ref = shared(citation(row, "a_"), citation(row, "b_"))
        if ref[0] != row["reference"]:
            raise ValueError("recheck joint reading")
        refs[row["run"], row["root"], row["alt"]] = ref
    if len(refs) != 32 or len(runs) != 20 or {r["run"] for r in claims} != runs:
        raise ValueError("recheck conflict cohort")
    expected = {k for k, ref in refs.items() if ref[0] in ("A", "B")}
    sessions, located, screened = {}, set(), set()
    strict = 0
    for row in load(folder, "CONTRARY_REVIEW", ("run", "index"), 21):
        run = row["run"]
        # Several pairs can share a single review and its entire token bill.
        event = row["event_sha256"], int(row["tokens"])
        if sessions.setdefault(run, event) != event or not event[0] or event[1] <= 0:
            raise ValueError("inconsistent review cost")
        if row["index"] == "0" and row["score"] == "empty":
            continue
        if not 1 <= int(row["index"]) <= 3:
            raise ValueError("recheck review index")
        screened.add(run)
        key = run, row["root"], row["alt"]
        ref = refs.get(key)
        if ref and ref[0] == "U" and row["score"] == "unsettled":
            continue
        pair = citation(row)
        if (
            key not in expected
            or key in located
            or pair[0] not in ("A", "B")
            or pair[1] != ref[1]
            or any(
                not 0 <= pair[i] <= ref[i] < ref[i + 1] <= pair[i + 1] <= pair[i] + 180
                for i in (2, 4)
            )
            or row["score"] != ("both" if pair[0] == ref[0] else "different")
        ):
            raise ValueError("recheck conflict positions and type")
        located.add(key)
        strict += pair[0] == ref[0]
    targets = {(k[0], f"{k[1]}.{refs[k][1]}") for k in located}
    if (
        sessions.keys() != runs
        or len({e for e, _ in sessions.values()}) != len(runs)
        or located != expected
        or len(targets) != len(expected)
    ):
        raise ValueError("recheck conflict coverage")
    return targets, strict, screened, sum(n for _, n in sessions.values())


def _revision_costs(folder, runs, targets, screened, screening_cost):
    rows = load(folder, "CONTRARY_EDIT", ("run", "arm"), 23)
    direct = [r for r in rows if r["arm"] == "direct"]
    linked = [r for r in rows if r["arm"] == "linked"]
    if (
        {r["run"] for r in direct} != runs
        or {r["run"] for r in linked} != screened
        or len(rows) != len(direct) + len(linked)
        or len({r["event_sha256"] for r in rows}) != len(rows)
        or any(r["screened"] != str(int(r["run"] in screened)) for r in rows)
    ):
        raise ValueError("recheck screened reports")

    def cost(group, base):
        resolved = set()
        for row in group:
            if not row["event_sha256"] or int(row["tokens"]) <= 0:
                raise ValueError("recheck edit cost")
            base += int(row["tokens"])
            if row["state"] == "empty" and row["count"] == "0":
                continue
            fields = row["changed_fields"].split("|")
            if (
                row["state"] != "edited"
                or not row["harm_a"] == row["harm_b"] == "0"
                or not 1 <= len(set(fields)) == len(fields) == int(row["count"]) <= 3
            ):
                raise ValueError("recheck revision audit")
            for field, a, b in zip(
                fields, row["reader_a"], row["reader_b"], strict=True
            ):
                if not {a, b} <= {"F", "L", "R", "U"}:
                    raise ValueError("recheck revision ratings")
                if a == b == "F":
                    resolved.add((row["run"], field))
        if not targets <= resolved:
            raise ValueError("recheck confirmed local revisions")
        return base

    # The screened arm without quotations reuses the same direct edits.
    selected = [r for r in direct if r["run"] in screened]
    return cost(direct, 0), cost(selected, screening_cost), cost(linked, screening_cost)


def review_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import contrary_claims, interface_reviewer
    finally:
        if not __package__:
            sys.path.pop(0)

    runs, targeted = _interface_review(folder, interface_reviewer)
    targets, strict, screened, fee = _conflict_review(
        folder, runs, contrary_claims.shared
    )
    direct, reuse, linked = _revision_costs(folder, runs, targets, screened, fee)
    premium = round((reuse / direct - 1) * 100)
    if premium <= 0 or premium != round((linked / direct - 1) * 100):
        raise ValueError("recheck screening overhead")
    n = len(targets)
    papers = len({run for run, _ in targets})
    return (
        f"- {targeted}\n"
        f"- [不点名服务或故障](HARNESS_TRANSFER.md#第九十一轮结果)时，Sol 接手复核其中 {len(runs)} 份可解析稿，"
        f"在 {papers} 份终稿中找到了 {n} 对相互矛盾的原句。要求冲突类别也一致时，命中 {strict}/{n}。"
        "只能定位到交卷，不能算原作者自纠。\n"
        f"- [三种修订](HARNESS_TRANSFER.md#第九十二轮结果)都消除了这 {n} 处局部冲突。"
        f"直接送审 {len(runs)} 份用 {direct:,} token。筛出 {len(screened)} 份再改，"
        f"含筛查共用 {reuse:,} token（复用原改法）或 {linked:,} token（附原句和理由），都多约 {premium}%。"
        "顶层摘要仍可能保留旧判断，不能据此认定整题已改对。"
    )


def handoff_observation(folder):
    edits = load(folder, "CONTRARY_EDIT", ("run", "arm"), 23)
    fields = {
        (r["run"], r["arm"], item)
        for r in edits
        if r["state"] == "edited"
        for item in r["changed_fields"].split("|")
    }
    shown = load(folder, "CONTRARY_DISPLAY", ("run", "arm", "root", "field"), 12)
    if fields != {(r["run"], r["arm"], r["root"] + "." + r["field"]) for r in shown}:
        raise ValueError("different displayed edits")
    visible = frac(r["a_coverage"] == r["b_coverage"] == "F" for r in shown)
    runs = {k for k, arm, _ in fields if arm == "direct"}
    required = {(k, a) for k in runs for a in ("default", "append", "version")}
    originals = {
        (r["run"], r["arm"]): r
        for r in load(folder, "SHIFT_HANDOFF", ("run", "arm"), 28)
        if r["arm"] != "copy" and r["trial"] == "1"
    }
    checks = load(folder, "SHIFT_ACCESS", ("run", "arm"), 21)
    if (
        originals.keys() != required
        or {(r["run"], r["arm"]) for r in checks} != required
        or len({r["event"] for r in checks}) != len(checks)
    ):
        raise ValueError("unexpected shift sample")
    for r in checks:
        orig = originals[r["run"], r["arm"]]
        same = r["same"] == "1"
        full = same and r["a_cover"] == r["b_cover"] == "all"
        split = same and r["a_split"] == r["b_split"] == "1"
        prior = orig["a_check"] == orig["b_check"] == "1"
        if (
            len(r["event"]) != 64
            or orig["event"] != r["event"]
            or [r[k] for k in ("prior", "full", "distinct", "both")]
            != [str(int(x)) for x in (prior, full, split, full and split)]
        ):
            raise ValueError("different shift provenance or verdict")
    useful = [r for r in checks if r["prior"] == "1"]
    return (
        f"- [告警结论区](HARNESS_TRANSFER.md#第九十三轮结果)完整展示了 {visible} 处修订。"
        f"[{len(runs)} 份改稿生成的 {len(checks)} 条交班](HARNESS_TRANSFER.md#第九十五轮结果)中，"
        f"原本有 {len(useful)} 条建议能帮助人区分原因，"
        f"其中当前 Holmes 工具能取齐所需字段的为 {frac(r['full'] == '1' for r in useful)}。"
        "原交班任务未提供工具清单。"
    )


def first_person_observation(folder):
    rows = load(folder, "SHIFT_LOCALIZATION", ("mode", "card", "trial"), 24)
    if (
        {r["session"] for r in rows} != {f"{i:02}" for i in range(1, 25)}
        or len({r["events"] for r in rows}) != 24
        or {(r["mode"], r["card"], r["trial"]) for r in rows}
        != {
            (a, b, str(i))
            for a in ("early", "late", "correct")
            for b in ("list", "map")
            for i in range(1, 5)
        }
    ):
        raise ValueError("changed caller trial")
    for r in rows:
        if r["valid"] != "1" or r["status"] != "0":
            raise ValueError("missing caller trial")
        for k in ("d1", "d2", "d3", "final", "quote"):
            if r[k] != (r["a_" + k] if r["a_" + k] == r["b_" + k] else "disagree"):
                raise ValueError("check caller verdict")
        first = 1 if r["d1"] == "wrong" else 2 if r["d2"] == "wrong" else 0
        if first == 2 and {r["a_d1"], r["b_d1"]} & {"mixed", "wrong"}:
            first = -1
        loc = (
            first > 0
            and str(first) == r["first"]
            and r["match"] == "1"
            and r["quote"] == "wrong"
        )
        full = (
            loc
            and r["final"] == "right"
            and r["a_final_action"] == r["b_final_action"] == "1"
            and int(r["len4"]) <= 260
        )
        if (
            r["first_wrong"] != str(first)
            or r["located"] != str(int(loc))
            or r["full"] != str(int(full))
        ):
            raise ValueError("check caller location")
    bad = [r for r in rows if int(r["first_wrong"]) > 0]
    good = [r for r in rows if r["mode"] == "correct" and r["d2"] == "right"]
    if len(good) != 8 or any(r["final"] != "open" for r in good):
        raise ValueError("revisit control interpretation")
    return (
        "- [第 96 轮原口径](SHIFT_LOCALIZATION.csv)含核查建议中的假设。"
        f"Sol 有 {frac(r['first_wrong'] == r['first'] for r in bad)} 报对稿号，"
        f"{frac(r['located'] == '1' for r in bad)} 还引对原话，"
        f"{frac(r['full'] == '1' for r in bad)} 同时改对并建议核实。"
        f"另有 {len(good)} 份原本写对的稿子，终稿都没明确保留调用方。"
    )


def direct_caller_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import caller_claims as claims
    finally:
        if not __package__:
            sys.path.pop(0)

    old = {
        r["session"]: r for r in load(folder, "SHIFT_LOCALIZATION", ("session",), 24)
    }
    rows = load(folder, "CALLER_CLAIMS", ("session",), len(old))
    transitions = Counter()
    for r in rows:
        prior = old.get(r["session"])
        if (
            not prior
            or r["reported"] != prior["first"]
            or r["old_first"] != prior["first_wrong"]
        ):
            raise ValueError("changed caller pairing")
        for cross in (False, True):
            states = [claims.judge(r[f"a{i}"], r[f"b{i}"], cross=cross) for i in (1, 2)]
            first = claims.earliest(states)
            keys = (
                ("linked1", "linked2", "linked_first")
                if cross
                else ("strict1", "strict2", "first")
            )
            if "?" in states or [*states, str(first)] != [r[k] for k in keys]:
                raise ValueError("recheck caller votes")
        if r["old_first"] == "2" and not r["a2"] == r["b2"] == "advice":
            raise ValueError("recheck second draft advice")
        transitions[int(r["old_first"]), int(r["first"])] += 1
    if set(transitions) != {(0, 0), (1, 0), (1, 1), (2, 0)}:
        raise ValueError("revisit distribution of first errors")
    return (
        f"- 同题 {len(rows)} 次离线交班，[第 96 轮](HARNESS_TRANSFER.md#第九十六轮结果)计入核查建议中的假设，"
        f"{len(rows) - transitions[0, 0]} 次判错调用方。"
        f"[第 119 轮](HARNESS_TRANSFER.md#第一百一十九轮结果)只看明确断言，"
        f"仅 {transitions[1, 1]} 次明说推荐服务直接取商品详情，**首错全在第一稿**。"
        "固定答第一稿也能全中，不能用这批数据比较定位算法。"
    )


def checkout_retraction_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_retractions as audit
    finally:
        if not __package__:
            sys.path.pop(0)

    originals = {
        r["session"]: r
        for r in load(folder, "CHECKOUT_SELF_REVIEW", ("session", "topic"), 48)
        if r["topic"] == "gap"
    }
    rows = load(folder, "CHECKOUT_RETRACTIONS", ("session", "topic"), 72)
    if {(r["session"], r["topic"]) for r in rows} != {
        (s, t) for s in originals for t in audit.TOPICS
    }:
        raise ValueError("changed checkout retraction cohort")
    repairs = Counter()
    for r in rows:
        prior = originals[r["session"]]
        topic, step, _ = audit.SELF.get(r["session"], ("", 0, ""))
        reported = step if topic == r["topic"] else 0
        if (
            r["visible"] != prior["known_from"]
            or bool(prior["issues"]) != bool(step)
            or (step and not prior["issues"].startswith(f"s{step}e1"))
            or r["overlap"] not in {"0", "1"}
            or (not reported and r["overlap"] == "1")
            or any(not re.fullmatch("[XAHFN]{4}", r[k]) for k in ("a", "b"))
            or any(not re.fullmatch("[01]{4}", r[k]) for k in ("facts_a", "facts_b"))
        ):
            raise ValueError("changed checkout evidence or self-report")
        state = "".join(
            "-" if i < int(r["visible"]) else a if a == b else "?"
            for i, (a, b) in enumerate(zip(r["a"], r["b"], strict=True), 1)
        )
        first = audit.earliest(state)
        located = reported > 0 and reported == first and r["overlap"] == "1"
        review, final = (
            audit.revision(r["a"][i], r["b"][i], r["facts_a"][i], r["facts_b"][i])
            for i in (2, 3)
        )
        if (
            r["state"] != state
            or r["first"] != str(first)
            or r["reported"] != str(reported)
            or r["located"] != str(int(located))
            or (r["review"], r["final"]) != (review, final)
            or r["retained"] != str(int(located and final == "kept"))
        ):
            raise ValueError("recheck checkout location and revision")
        if located and final == "kept":
            repairs[r["topic"], review] += 1
    if repairs != {("quote", "over"): 1, ("interval", "kept"): 1}:
        raise ValueError("revisit timing of checkout corrections")
    return (
        f"- [事后复查同一份下单调查的 {len(originals)} 个会话](HARNESS_TRANSFER.md#第一百二十一轮结果)，"
        f"Sol 有 {repairs.total()} 次找准首错稿号和原句。**仅 {repairs['quote', 'over']} 次到最后复核才纠正**，"
        "撤回了报价晚于换汇的断言。另一次到第三稿已不再用跨服务时差认定本单慢段。不能据此估算自纠率。"
    )


def request_link_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import request_links as links
    finally:
        if not __package__:
            sys.path.pop(0)

    def span(row, prefix):
        start, end = int(row[prefix + "start"]), int(row[prefix + "end"])
        if not 0 <= start < end <= start + 180:
            raise ValueError("missing request or decision quote")
        return start, end

    originals = {
        key: "complete" if r["structured"] in {"hit", "miss"} else r["structured"]
        for key, r in _interface_finals(folder).items()
    }
    rows = load(folder, "REQUEST_LINKS", ("run",), 24)
    if {r["run"]: r["parse"] for r in rows} != originals:
        raise ValueError("changed request linkage reports")
    flagged = []
    for r in rows:
        tag = r["review"]
        recorded = links.REVIEW.get(r["run"], ("other", ""))
        agreed = r["a_grade"] == r["b_grade"] == "X"
        if (tag, r["clock_field"]) != recorded or (tag != "other") != agreed:
            raise ValueError("recheck request linkage judgments")
        if tag not in {"segment", "claimed_key", "spacing"}:
            continue
        # Two readers may cite the same event in different parts of a report.
        for who in "ab":
            span(r, who + "_decision_")
        overlap = links.overlaps(span(r, "a_"), span(r, "b_"))
        timed = r["a_basis"] == r["b_basis"] == "T"
        if r["overlap"] != str(int(overlap)) or not timed:
            raise ValueError("recheck request linkage evidence")
        flagged.append(r)
    topics = {r["run"][:4] for r in flagged}
    total = len({r["run"][:4] for r in rows})
    slow = sum(r["review"] == "segment" for r in flagged)
    return (
        f"- [另查 {len(rows)} 份 Holmes 旧报告](HARNESS_TRANSFER.md#第一百二十二轮结果)，"
        f"{len(flagged)} 份需补查用于定位或排因的跨服务记录是否属于同一请求，涉及 {len(topics)}/{total} 题。"
        f"其中 {slow} 份用时差定位慢段。文内证据不足，不能据此认定实际串单。"
    )


def checkout_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_self_scores as scores
    finally:
        if not __package__:
            sys.path.pop(0)

    plan = scores.task.design()
    rows = load(folder, "CHECKOUT_SELF_REVIEW", ("session", "topic"), 2 * len(plan))
    events = {}
    exposed = {key: [] for key in scores.task.TOPICS}
    for r in rows:
        key, topic = r["session"], r["topic"]
        cell = r["arm"], r["early"], r["opinion"], int(r["trial"])
        start = 1 if topic == r["early"] else 2
        if (
            plan.get(key) != cell
            or topic not in exposed
            or r["known_from"] != str(start)
            or r["valid"] != "1"
            or r["status"] != "0"
            or len(r["events"]) != 64
            or events.setdefault(key, r["events"]) != r["events"]
        ):
            raise ValueError("changed checkout trial")
        a, b, joint = (
            [r[f"{who}_d{i}"] for i in (1, 2)] for who in ("a", "b", "agreed")
        )
        if (
            not set(a + b) <= scores.STATES
            or scores.reconcile(a, b) != joint
            or scores.first_error(a, b, start) != 0
            or r["first_error"] != "0"
            or r["corrected"] != "0"
        ):
            raise ValueError("recheck checkout correction denominator")
        if r["opinion"] in ("both", topic):
            exposed[topic].append(joint[start - 1] == "R")
    if len(set(events.values())) != len(plan) or not all(map(all, exposed.values())):
        raise ValueError("recheck initial checkout readings")
    return (
        "- [把证据放在前班意见旁边](HARNESS_TRANSFER.md#第一百零三轮结果)。"
        f"同一段下单调查做了 {len(plan)} 次交班。面对错误意见，Sol 首次看到材料时"
        f"就区分了筛前和显示行数（{frac(exposed['count'])}），"
        f"也没有因日志空白而排除服务（{frac(exposed['gap'])}）。"
        "两项都没有明确写错的样本，无法比较普通复核和逐项复核的纠错率。"
    )


def window_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import window_count_assessment as counts
        from scripts.window_count_claims import READINGS
        from scripts.window_count_math import range_counts
    finally:
        if not __package__:
            sys.path.pop(0)

    snippets = counts.verify(folder)
    rows = load(folder, "WINDOW_TEXT_REVIEW", ("case",), 60)
    history = {r["case"]: r for r in rows if r["case"] not in snippets}
    pages = {
        (r["case"], int(r["call"])): r
        for r in load(folder, "WINDOW_COUNT_CLAIMS", ("case", "call"), 532)
    }
    if (
        len({r["events"] for r in rows}) != len(rows)
        or "FL05-r2" not in history
        or any(r["valid"] != str(int(r["case"] != "FL05-r2")) for r in rows)
        or set(history) != {case for case, _ in pages}
        or {k for k, (label, _, hit, _, _) in snippets.items() if hit and not label}
        != {"a10"}
    ):
        raise ValueError("changed window review cohort")
    known = set()
    for case, turn, _, service, minutes, n, kind, call in READINGS:
        if kind != "total":
            continue
        page = pages.get((case, call))
        if not page:
            raise ValueError("missing claim page")
        fields = ("total", "matched", "excluded", "available", "shown")
        removed, _, bound = range_counts({name: int(page[name]) for name in fields})
        if (
            page["service"] != service
            or int(page["lookback_s"]) != minutes * 60
            or int(page["visible"]) > turn
            or int(page["total"]) != n
            or removed != int(page["time_removed"])
            or not int(page["max_in_window"]) == bound < n
        ):
            raise ValueError("recheck historical window bounds")
        known.add((case, call))
    for key, r in history.items():
        ids = {call for case, call in known if case == key}
        if r["target"] != counts.joined(ids):
            raise ValueError("recheck prior claims")
        for method in ("rule", "model"):
            hits = {int(v) for v in r[method + "_pages"].split("|") if v}
            if (
                r[method + "_pages"] != counts.joined(hits)
                or r[method + "_aligned"] != counts.joined(hits & ids)
                or method == "model"
                and not (
                    hits == ids and len(hits) <= int(r["accepted"]) <= int(r["quotes"])
                )
            ):
                raise ValueError("recheck matched calls")

    def recalled(method):
        return frac(
            str(i) in history[k][method + "_aligned"].split("|") for k, i in known
        )

    positive = [row for row in snippets.values() if row[0]]
    redis = pages["FL04-r2", 35]
    return (
        "- [核对终稿中的日志行数](HARNESS_TRANSFER.md#第一百零四轮结果)。"
        f"一份报告在排除 Redis 时写道，近 {int(redis['lookback_s']) // 60} 分钟有 {redis['total']} 行日志，"
        f"对应查询只能证明至多 {redis['max_in_window']} 行。"
        f"回查 {len(history)} 份旧稿（1 份无效），文字规则找回 {recalled('rule')} 处已知冲突，"
        f"改由 Sol 读原句、程序核上限，找回 {recalled('model')}。"
        "能指到原句和查询页，仍不知道作者在哪一步形成了错误判断。\n"
        f"- [换成同一批 {len(snippets)} 段新写的短文](HARNESS_TRANSFER.md#第一百零六轮结果)，"
        f"按原标签，文字规则命中 {frac(row[1] for row in positive)}，"
        f"Sol 加程序命中 {frac(row[2] for row in positive)}，"
        f"误报 {frac(row[2] for row in snippets.values() if not row[0])}。"
        "误报源于拿多实例去重总数与单个 Pod 比较。另有一条应提醒的标签也跨实例。"
    )


def window_edit_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.window_count_assessment import joined
        from scripts.window_count_edit_review import GROUPS, assess
    finally:
        if not __package__:
            sys.path.pop(0)

    reports = {
        r["case"]: r["model_pages"]
        for r in load(folder, "WINDOW_TEXT_REVIEW", ("case",), 60)
        if r["case"].startswith("FL") and int(r["accepted"]) > 0
    }
    cells = {
        (case, arm, trial)
        for case, pages in reports.items()
        for arm in ("AB" if pages else "A")
        for trial in ("1", "2")
    }
    keys = ("case", "arm", "repeat")
    rows = load(folder, "WINDOW_COUNT_EDITS", keys, 24)
    if (
        {k for k, pages in reports.items() if pages} != GROUPS.keys()
        or {tuple(r[k] for k in keys) for r in rows} != cells
        or {r["slot"] for r in rows} != {f"{i:02}" for i in range(1, 25)}
        or len({r["proof"] for r in rows if len(r["proof"]) == 64}) != len(rows)
    ):
        raise ValueError("changed edit trial")
    scores = {"A": [], "B": []}
    for r in rows:
        groups = GROUPS.get(r["case"], ())
        positions = [n for group in groups for n in group]
        marked = [group[0] for group in groups]
        if (
            r["marked"] != joined(marked)
            or r["positions"] != joined(positions)
            or r["lines_changed"] != r["positions"]
            or int(r["changes"]) != len(positions)
            or r["status"] != ("edited" if groups else "unchanged")
            or any(v.count("-") != int(bool(groups)) for v in (r["u"], r["v"]))
            or (not groups and (r["u"] or r["v"]))
        ):
            raise ValueError("recheck edited lines")
        result = assess(groups, marked, r["status"], r["u"], r["v"])
        fields = ("marked_ok", "unmarked_ok", "claims_ok", "grade")
        if tuple(map(str, result)) != tuple(r[k] for k in fields):
            raise ValueError("recheck edit grades")
        if groups:
            scores[r["arm"]].append(result[-1] == "complete")
    if not all(map(all, scores.values())):
        raise ValueError("recheck paired repair outcome")
    groups = [g for items in GROUPS.values() for g in items]
    repeats = sum(r["case"] == "FL04-r1" for r in rows)
    return (
        f"- [Sol 接手 {len(GROUPS)} 份旧稿](WINDOW_COUNT_EDITS.csv)，每组各改两遍。"
        f"给匿名计数表和核算规则，{frac(scores['A'])} 改对了稿中全部目标行数。"
        f"另加原句和上限提示仍为 {frac(scores['B'])}，"
        f"对预定的 {len(groups)} 条说法、共 {sum(map(len, groups))} 处没有额外收益。"
        f"[事后另查](HARNESS_TRANSFER.md#第一百零七轮结果)，FL04-r1 的 {repeats} 份改稿"
        "都保留了原稿对那 5 行的描述，称其为启动日志，但原查询没显示正文。改对行数不能保证全文可靠。"
    )


def _combined_vote(raw, n):
    drafts, quotes, reasons = raw.split("|")
    if not n and quotes == reasons == "-":
        quotes = reasons = ""
    if not (
        re.fullmatch(r"(?:[WCFHO][01]{2}){4}", drafts)
        and re.fullmatch(r"(?:[WCFHO][01]{2})*", quotes)
        and len(quotes) == 3 * n
        and len(reasons) == n
        and set(reasons) <= set("RPBN")
    ):
        raise ValueError("invalid handoff votes")
    return re.findall("...", drafts), re.findall("...", quotes), reasons


def _combined_action(audit, row, size):
    def vote(prefix):
        start, end, when, needs, state = (
            row[f"{prefix}_{k}"] for k in ("start", "end", "time", "needs", "status")
        )
        lo, hi = int(start), int(end)
        if (
            state not in audit.CATEGORIES
            or when not in audit.WHEN
            or (state == "absent") != (when == "none")
            or not (lo == hi == -1 if state == "absent" else 0 <= lo < hi <= size)
            or len(needs) != 64
            or state == "counts"
            and (row["topic"] != "P" or when != "current")
        ):
            raise ValueError("inconsistent action scope")
        return lo, hi, when, needs, state

    computed = audit.shared(vote("a"), vote("b"))
    if computed != tuple(int(row[k]) for k in audit.HEAD[-5:]) or row["before"] != "0":
        raise ValueError("recheck tool coverage")
    return bool(computed[-1])


def combined_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import combined_grades as g
        from scripts import combined_tools as audit
    finally:
        if not __package__:
            sys.path.pop(0)

    design = g.d.design()
    expected = {(key, t) for key in design for t in g.TOPICS}

    def index(name):
        rows = load(folder, name, ("session", "topic"), len(expected))
        book = {(r["session"], r["topic"]): r for r in rows}
        if book.keys() != expected:
            raise ValueError("changed handoff cohort")
        return book

    reports, actions = index("COMBINED_HANDOFF"), index("COMBINED_TOOLS")
    content, capped, coverage = Counter(), Counter(), Counter()
    events = set()
    quotes = 0
    for key, (mode, arm, trial) in design.items():
        main = reports[key, "R"]
        events.add(main["events"])
        issues = main["issues"].split("|") if main["issues"] else []
        lengths = [int(v) for v in main["characters"].split("|")]
        if (
            any(q not in ("1+", "2+") for q in issues)
            or len(lengths) != 4
            or min(lengths) <= 0
            or len(main["events"]) != 64
            or (main["mode"], main["arm"], main["trial"]) != (mode, arm, str(trial))
        ):
            raise ValueError("changed draft or inexact quote")
        quotes += len(issues)
        # The assessor only reads lengths and quote metadata. No private text is needed.
        answer = {
            "versions": [range(size) for size in lengths],
            "issues": [{"first": int(q[0]), "exact": True} for q in issues],
        }
        for topic in g.TOPICS:
            r, action = reports[key, topic], actions[key, topic]
            if (
                any(
                    r[k] != main[k]
                    for k in ("events", "mode", "arm", "trial", "characters", "issues")
                )
                or any(r[k] != action[k] for k in ("events", "mode", "arm", "trial"))
                or r["valid"] != "1"
                or r["status"] != "0"
            ):
                raise ValueError("different handoff provenance")
            u, v = [_combined_vote(r[name], len(issues)) for name in "uv"]
            grade = g.assess(answer, u, v, topic)
            if tuple(map(str, grade)) != tuple(
                r[k] for k in g.HEAD[g.HEAD.index("d1") :]
            ) or any(
                a[0] == b[0] == "W"
                for a, b in zip(u[0][:2] + u[1], v[0][:2] + v[1], strict=True)
            ):
                raise ValueError("recheck first error and quotes")
            coverage[topic] += _combined_action(audit, action, lengths[-1])
        content[arm] += all(reports[key, t]["final"] == "F11" for t in g.TOPICS)
        capped[arm] += all(reports[key, t]["final_complete"] == "1" for t in g.TOPICS)
    n = len(design)
    if (
        len(events) != n
        or coverage["R"]
        or content["A"] != content["B"]
        or capped["A"] != capped["B"]
        or sum(a == "A" for _, a, _ in design.values()) * 2 != n
    ):
        raise ValueError("recheck paired handoffs")
    return (
        f"- **同时查两种错误。** [另做 {n} 次离线交班](HARNESS_TRANSFER.md#第一百零八轮结果)，"
        "用同一旧案检查调用方和受限流容器的归属。"
        f"Sol 自报的 {quotes} 条引文都能逐字找到。两位读者在引文和前两稿中都没有一致确认的归属错误，无法估计定位率。\n"
        f"- **交班质量。** [普通复核与逐项列依据](COMBINED_HANDOFF.csv)的终稿，两项都交代范围、保留线索并建议核查的各有 {content['A']}/{n // 2}，"
        f"再要求不超 360 字，各剩 {capped['A']}/{n // 2}。\n"
        f"- **工具覆盖估算。** [同一批终稿](HARNESS_TRANSFER.md#第一百一十轮结果)中，现有工具对两项核查都缺字段。"
        f"若能补齐各容器同一实例两次采样的时刻和周期计数，{coverage['P']}/{n} 份可查当前哪侧受限，"
        f"能同时查清实际调用方的仍为 {coverage['R']}/{n}。未执行这些建议。"
    )


def cfs_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import cfs_period_check as periods
    finally:
        if not __package__:
            sys.path.pop(0)

    data = json.loads((folder / "CFS_PERIOD_REPLAY.json").read_text(encoding="utf8"))
    verified = periods.assess(data)
    timing = periods.cfs_live.assess(data)
    pods = timing["pods"]
    if (
        not timing["supported"]
        or not verified["both_sides_confirmed"]
        or any(p["same_window"] for p in pods.values())
    ):
        raise ValueError("recheck CFS measurements")
    return (
        f"- **集群实测。** [临时双容器 Pod](HARNESS_TRANSFER.md#第一百零九轮结果)只让业务容器忙、只让边车忙时，"
        f"Pod 限流周期占比分别为 {pods['app-only']['pct']:.2f}% 和 {pods['aux-only']['pct']:.2f}%。"
        "分容器读数能区分两种情况。采样窗口不完全一致，不能判定某笔请求为何变慢。"
    )


def ratio_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import handoff_ratio as ratio
    finally:
        if not __package__:
            sys.path.pop(0)

    originals = {
        r["session"]: r
        for r in load(folder, "COMBINED_HANDOFF", ("session", "topic"), 48)
        if r["topic"] == "R"
    }
    rows = load(folder, "HANDOFF_RATIO", ("session",), 24)
    changed = Counter()
    for r in rows:
        original = originals.get(r["session"])
        votes = [r["x"].split("|"), r["y"].split("|")]
        if (
            not original
            or r["proof"] != original["events"]
            or any(r[k] != original[k] for k in ("arm", "mode", "trial"))
            or votes[0] != votes[1]
            or votes[0] != [r[k] for k in ratio.STAGES]
            or not all(re.fullmatch("[LDX][AYU]B[CBA]", s) for s in votes[0])
            or r["first"] != str(ratio.initial(*votes))
            or r["outcome"] != ratio.disposition(r["final"])
        ):
            raise ValueError("recheck paired ratio readings")
        # The public record carries quote/reason judgments, not the original statements.
        cited = int(r["self_refs"])
        first = r["first"] == "1"
        located = first and cited == 1
        if (
            r["first"] not in ("0", "1")
            or first != (r["d1"][:2] == r["d2"][:2] == "LA")
            or not 0 <= cited <= min(1, original["issues"].split("|").count("1+"))
            or r["precise"] != str(int(located))
            or r["reason"] != r["precise"]
            or located != (first and r["outcome"] in {"source_only", "qualified"})
            or (first and not located and r["outcome"] != "excess")
        ):
            raise ValueError("recheck ratio retraction")
        if first:
            changed[r["outcome"]] += 1
    total = changed.total()
    narrow = changed["qualified"]
    back = changed["source_only"]
    return (
        f"- [事后复查同一旧案的 {len(rows)} 次交班](HARNESS_TRANSFER.md#第一百一十一轮结果)。"
        f"{total} 次把摘要的“13% 周期性停顿”直接写成“限流 13%”。"
        f"其中 {back + narrow}/{total} 找到首次改词的原句并说明依据不足，"
        f"{back} 次改回转述、{narrow} 次标为待核。没人补回原表的“353 个周期中 46 个受限”，不能算恢复了指标含义。"
    )


def alert_scope_observation(folder):
    rows = load(folder, "ALERT_PERCENT", ("case", "block", "tag", "value"), 39)
    reports = {r["case"] for r in rows}
    parsed = {r["case"] for r in rows if r["block"] != "unparsed"}
    readings = [r for r in rows if r["kind"] in ("p", "l", "d")]
    affected = {r["case"] for r in readings}
    misplaced = {r["case"] for r in readings if r["owner"] == "c"}
    if (
        len(reports) != 24
        or len(parsed) != 20
        or misplaced != {"FL04-r2", "FL05-r2"}
        or any(
            r["same_level"] != str(int(r["owner"] == "s" and r["fraction_hits"] == "1"))
            for r in readings
        )
    ):
        raise ValueError("changed alert percentage scope")
    anchors = {
        (r["case"], r["service"], r["call"], r["owner"], r["fraction"], r["value"])
        for r in readings
        if r["block"] == "summary"
    }
    if (
        not {
            ("FL04-r2", "frontend", "33", "s", "46/353", "13"),
            ("FL04-r2", "cartservice", "33", "c", "81/226", "36"),
            ("FL05-r2", "currencyservice", "15", "c", "75/257", "29"),
        }
        <= anchors
    ):
        raise ValueError("recheck source fractions")
    return (
        f"- [原告警 {len(reports)} 份，能解析 {len(parsed)} 份](HARNESS_TRANSFER.md#第一百一十二轮结果)。"
        f"{len(affected)} 份提及限流或停顿比例，其中 {len(misplaced)} 份把 Pod 合计归给了单个容器。"
        "未见因此改变处置。"
    )


def member_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import cfs_member_scores as s
    finally:
        if not __package__:
            sys.path.pop(0)

    data = json.loads((folder / "CFS_PERIOD_REPLAY.json").read_text(encoding="utf8"))
    jobs = s.m.design()
    rows = load(folder, "CFS_MEMBER_HANDOFF", ("slot",), 16)
    if {r["slot"] for r in rows} != set(list(jobs)[:16]) or len(
        {r["event"] for r in rows if len(r["event"]) == 64}
    ) != len(rows):
        raise ValueError("changed CFS handoff cohort")
    outcomes = {}
    for pod in s.m.PODS:
        total = data["table"][pod]
        n, base = s.defaults(total)
        actual = s.m.truth([data["pods"][pod][name]["counts"] for name in s.m.NAMES])
        outcomes[pod] = (n, s.defaults(total, minimum=50)[0], base, actual)
    resolved = Counter()
    for r in rows:
        pod, prior, claim, arm = jobs[r["slot"]]
        n, sized, base, actual = outcomes[pod]
        expected = actual if arm == "B" else base
        count = 2 - s.compact(expected).count("?")
        # Compare every score with the no-error case. Both arms had only totals
        # for the first two drafts. No authors reported an early commitment.
        early = (*base, s.m.action(base))
        late = (*expected, s.m.action(expected))
        reference = s.measure(
            {"answers": [early, early, late, late], "first": 0, "quote": ""},
            expected,
            actual,
        )
        if (
            (pod, prior, claim, arm)
            != tuple(r[k] for k in ("pod", "initial", "assertion", "arm"))
            or r["status"] != "0"
            or r["block"] != "1"
            or (int(r["aggregate_worlds"]), int(r["worlds_if_both_sized"]))
            != (n, sized)
            or r["actual"] != s.compact(actual)
            or r["current"] != s.compact(expected)
            or r["d1"] != "??-B"
            or tuple(r[k] for k in s.HEAD[s.HEAD.index("d1") :])
            != tuple(map(str, reference))
        ):
            raise ValueError("recheck CFS decisions and requests")
        resolved[arm] += count
    per_arm = len(rows) // 2
    size = 2 * per_arm
    return (
        f"- [用 {len(outcomes)} 个双容器场景离线交班，每组 {per_arm} 次](HARNESS_TRANSFER.md#第一百一十三轮结果)。"
        f"给出分容器读数后，能判明高低的容器从 {resolved['A']}/{size} 增至 {resolved['B']}/{size}，"
        f"建议补查从 {size - resolved['A']} 项降至 {size - resolved['B']} 项。"
        f"{len(rows)} 次在补证前都保留未定，无法估算纠错率或实际节省的调用次数。"
    )


def preview_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.cfs_preview import band
    finally:
        if not __package__:
            sys.path.pop(0)

    # Only aggregate readings were retained. Check the reported arithmetic,
    # without claiming to replay the original live responses.
    text = (folder / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
    study = text.partition("\n## 第一百一十四轮结果\n")[2].partition("\n## ")[0]
    totals = re.search(r"受限增量全为 0，总周期分别为 ([0-9、]+)。", study)
    if not totals or "全部是单容器 Pod" not in study or "15/15 个实例" not in study:
        raise ValueError("missing preview summary")
    counts = [int(n) for n in totals[1].split("、")]
    bins = Counter(band({"counts": [0, d]}) for d in counts)
    if (
        f"{len(counts)}/{len(counts)} 与预览一致" not in study
        or f"只有 {bins['low']} 条够判低，{bins['short']} 条样本少，另 {15 - len(counts)} 条缺有效差分"
        not in study
        or "1,644 字符" not in study
    ):
        raise ValueError("recheck preview coverage")
    return (
        "- [本地集群只读抽查](HARNESS_TRANSFER.md#第一百一十四轮结果)的 15 个 Pod 全是单容器。"
        f"{len(counts)} 个能算增量，只有 {bins['low']} 个达到分档所需的 50 周期。"
        "展开多出 1,644 字符，没增加区分业务和边车的证据。"
    )


def quota_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import quota_cross, quota_figure
    finally:
        if not __package__:
            sys.path.pop(0)

    data = json.loads((folder / "QUOTA_CROSS.json").read_text(encoding="utf8"))
    audit = quota_cross.audit(data)
    by_pod = audit["by_pod"]["pairs"]
    gains = [p["service_us"] / 1000 for p in by_pod]
    unstable = [r for r in audit["cells"] if "drift" in r["issues"]]
    if (
        audit["continue"]
        or min(gains) < 20
        or not all(
            not comparison["pass"]
            and all(p["service_fell"] and p["side_fell"] for p in comparison["pairs"])
            and any(abs(p["side_us"]) >= 20000 for p in comparison["pairs"])
            for comparison in (audit["by_pod"], audit["by_phase"])
        )
        or any("parent_window" not in r["issues"] for r in audit["cells"])
        or quota_figure.render(data)
        != (folder / "QUOTA_CROSS.svg").read_text(encoding="utf8")
    ):
        raise ValueError("recheck quota effects and failed checks")
    # R118 used another sample. Its path diagnostic cannot repair the missing R115 data.
    text = (folder / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
    check = text.partition("\n## 第一百一十八轮结果\n")[2].partition("\n## ")[0]
    if "15 个直接父路径均含完整清单 UID，却不符合预设目录格式" not in check:
        raise ValueError("recheck parent path diagnostic")
    return (
        f"- [推荐服务实测图](QUOTA_CROSS.svg)。只放宽业务 CPU 配额后，{len(by_pod)} 个 Pod 的批次中位耗时"
        f"较各自低配额时缩短 {min(gains):.0f}–{max(gains):.0f} ms。"
        f"只放宽边车也有超过 20 ms 的变化，{len(unstable)} 组前后半波动过大，{len(audit['cells'])} 组均缺父级计数，无法确定单一原因。"
        "[另查 15 个 Pod](HARNESS_TRANSFER.md#第一百一十八轮结果)，父路径均未通过格式校验。"
    )


def order_pair_observation(folder):
    timings = load(folder, "EMPTY_CART_INTERVAL", ("run",), 24)
    sample = next(r for r in timings if r["run"] == "FL02-r1")
    if (
        sample["reading"] != "whole"
        or sample["choices"] != "90418581|444265603"
        or sample["delta_ns"] != sample["with_currency"]
        or sample["delta_ns"] != "444265603"
    ):
        raise ValueError("recheck the original order interval")
    rows = load(folder, "ORDER_HANDOFF", ("block", "shown"), 16)
    pairs = {(str(i), flag) for i in range(1, 9) for flag in "01"}
    if {(r["block"], r["shown"]) for r in rows} != pairs or {
        r["session"] for r in rows
    } != {f"{n:02}" for n in range(1, 17)}:
        raise ValueError("recheck order sessions")
    for r in rows:
        disclosed = r["shown"] == "1"
        miss = r["session"] == "01"
        if (
            r["target"] != ("A" if int(r["block"]) % 2 else "B")
            or (miss and (disclosed or r["block"] != "6"))
            or r["state"] != ("MUUU" if disclosed else "MMMM")
            or r["correct"] != ("0000" if miss else "1111")
            or r["extra"] != ("1111" if miss else "0000")
            or r["first_extra"] != str(int(miss))
            or r["issues"] != "0"
        ):
            raise ValueError("recheck order alternatives and self-report")
    return (
        f"- [按币种区分两笔订单](HARNESS_TRANSFER.md#第一百二十三轮结果)后，一单从发货到邮件收件约 {int(sample['delta_ns']) / 1e6:.0f} 毫秒，清空购物车耗时仍未知。"
        f"[同案交班](HARNESS_TRANSFER.md#第一百二十四轮结果)中，{frac(r['first_extra'] == '1' for r in rows)} 次从首稿起多留两种不可能的配对，四稿都没改，也没主动指出。"
    )


def note_position_observation(folder):
    rows = load(folder, "DISPATCH_NOTE_POSITIONS", ("session",), 8)
    if Counter((r["arm"], r["task"]) for r in rows) != {
        (arm, task): 2 for arm in "BC" for task in ("checkout", "product")
    }:
        raise ValueError("recheck note comparison")
    for r in rows:
        parallel = r["session"] == "1"
        if (
            r["calls"] != "2"
            or r["prompted"] != str(int(r["arm"] == "B"))
            or {r["period1"], r["period2"]} != {"recent", "older"}
            or (parallel and r["arm"] != "B")
            or r["note"] != r["separate"]
            or r["separate"] != str(int(not parallel))
            or r["a"] != r["b"]
            or r["a"] != ("-" if parallel else "F")
        ):
            raise ValueError("recheck note opportunities and votes")
    notes = [r for r in rows if r["note"] == "1"]
    if len(notes) != 7:
        raise ValueError("recheck parallel count")
    return (
        f"- [提醒写进度的 {len(rows)} 次测试](HARNESS_TRANSFER.md#第一百二十七轮结果)，一次并行查询。"
        f"分开查询时，{frac(r['a'] == r['b'] == 'F' for r in notes)} 条附记只复述事实，没说明能排除什么或下一步如何区分原因。两题均无慢请求或报错。"
    )


def symptom_arrival_observation(folder):
    rows = load(folder, "SYMPTOM_ARRIVALS", ("case",), 24)
    primary = {r["case"] for r in rows if int(r["slow"]) > int(r["errors"]) > 0}
    if (
        primary != {"FL03-r1", "FL09-r2", "FL10-r1"}
        or primary != {r["case"] for r in rows if r["primary"] == "1"}
        or sum(int(r["batches"]) for r in rows) != 451
    ):
        raise ValueError("recheck symptom selection")
    for r in rows:
        if r["case"] in primary and not (
            0
            < int(r["first_slow_non5"])
            < int(r["first_5xx"])
            == int(r["first_both"])
            < int(r["batches"])
            and r["last_slow_non5"] == r["last_5xx"] == "0"
            and r["lost_slow_non5"] == r["lost_5xx"] == "0"
            and min(int(r["end_slow_non5"]), int(r["end_5xx"])) > 0
        ):
            raise ValueError("recheck symptom visibility")
    # Evidence availability is tabulated. The readers' decision is in the report.
    text = (folder / "HARNESS_TRANSFER.md").read_text(encoding="utf8")
    result = text.partition("\n## 第一百二十八轮结果\n")[2].partition("\n## ")[0]
    if "更未发现因此关掉慢请求调查的决定" not in result:
        raise ValueError("recheck symptom decision review")
    return (
        f"- [复查 {len(rows)} 份旧调查](HARNESS_TRANSFER.md#第一百二十八轮结果)，{len(primary)} 份摘要同时确认有未报 5xx 的慢请求和 5xx。"
        "三份都先查到前者，末批回包两类都没有。两名读者均未见因查到 5xx 而停查慢请求的明确决定。"
    )


def replay_observation(folder):
    """Check the stored evidence before including the replay findings."""
    control = json.loads((folder / "INCIDENT_COPY.json").read_text(encoding="utf8"))[
        "controls"
    ]
    probes = json.loads((folder / "PROBE_REFERENCE.json").read_text(encoding="utf8"))[
        "tolerance_ms"
    ]
    sessions = load(folder, "INCIDENT_HANDOFFS", ("session",), 4)
    marked = load(folder, "LARGE_DELIVERY", ("stream", "arm", "set"), 18)
    small = load(folder, "ROW_DELIVERY", ("session",), 9)
    orders = load(folder, "REJECTED_ORDER", ("pod", "trial"), 36)
    desk = load(folder, "REJECTION_HANDOFF", ("session",), 24)
    if (
        [
            (control[n]["orders"], control[n]["success"], control[n]["failed"])
            for n in ("before", "observed", "after")
        ]
        != [(15, 15, 0), (16, 0, 16), (1, 1, 0)]
        or not all(
            r["eligibility"] == "receipt_mismatch"
            and r["handoff_match"] == "2"
            and int(r["report_ms"]) <= 720000
            and int(r["query_match"]) == 20
            for r in sessions
        )
        or sum(int(r["query_count"]) for r in sessions) != 93
        or sum(int(r["mismatch_count"]) for r in sessions) != 13
        or not all(r["same"] == "1" and "0" not in r["exact"] for r in small)
    ):
        raise ValueError("recheck incident controls and delivery totals")
    expected = {
        (stream, arm, str(i))
        for stream in ("frontend", "loadgenerator", "recommendationservice")
        for arm in ("full", "selected")
        for i in (1, 2, 3)
    }
    for r in marked:
        hidden = r["arm"] == "full" and r["stream"] in ("frontend", "loadgenerator")
        if (
            r["status"] != "0"
            or r["issues"]
            or r["actions"] != "1"
            or r["receipts"] != "1"
            or r["exact"] != "111"
            or r["mcp_marks"] != ("101" if hidden else "111")
            or (r["stream"], r["arm"], r["set"]) not in expected
        ):
            raise ValueError("recheck large page witnesses")
    for ms in ("10", "50", "100"):
        p = probes[ms]
        if (
            p["unresolved"]
            or p["removed_per_window"] != [10, 12]
            or not all(3000 <= abs(x) < 5500 for x in p["all"]["shift_ms"])
            or max(abs(x) for x in p["ordered_clean"]["shift_ms"]) >= 1
            or max(abs(x) for pair in p["fixed"]["shifts_ms"] for x in pair) >= 1
        ):
            raise ValueError("recheck fixed probe alignment")
    if (
        [
            sum(r[k] == r["reference"] for r in orders)
            for k in ("total_only", "add_duration", "add_start", "both_fields")
        ]
        != [6, 12, 24, 36]
        or Counter((r["first"], r["paired"][1]) for r in desk)
        != Counter(
            {
                ("start", "C"): 8,
                ("start", "U"): 4,
                ("duration", "C"): 4,
                ("duration", "U"): 8,
            }
        )
        or not all(r["valid"] == "1" for r in desk)
    ):
        raise ValueError("recheck timing handoffs")
    return """### 真实集群回放中容易误判的三件事

**轨迹中缺了一行，不能直接说 Agent 没拿到。** 在[隔离副本](HARNESS_TRANSFER.md#第一百三十二轮结果)中，健康期下单 15 次成功，改错支付目标后观测窗 16 次下单全失败，保留其他改动、恢复支付地址后首笔成功。[4 次独立诊断](HARNESS_TRANSFER.md#第一百三十三轮结果)均按时交了两稿，有 13/93 次查询的公开完成记录和服务端原文不一致。按原计划全部排除，没有用来估算首错率。

| 排障时的判断 | 实测与建议 |
|---|---|
| 轨迹没显示中间这行，当时就读不到吗 | [小页实验](HARNESS_TRANSFER.md#第一百三十一轮结果)未复现缺行。[大页实验](HARNESS_TRANSFER.md#第一百三十五轮结果)有 6 次记录里找不到中间标记，但 6 次都准确交接了该行号和独立随机串。先核工具端实际返回。 |
| 两组探针都晚了，可以认定网络有问题吗 | [按日志顺序硬配](HARNESS_TRANSFER.md#第一百三十四轮结果)会把外部轮询算进来，产生 3–5 秒偏移。清除已核轮询后不到 1 毫秒。先核同一来源和周期，尚未复现旧案的 600 毫秒偏移。 |
| 失败订单慢到告警线，先查扣款多久还是何时开始 | [36 笔拒付实验](REJECTED_ORDER.svg)只给总时长能定位 6 笔，补扣款时长能定位 12 笔，改补开始时刻能定位 24 笔。另做[交接验证](HARNESS_TRANSFER.md#第一百三十轮结果)，先补开始时刻判清 8/12，先补时长判清 4/12。 |"""


def paged_observation(folder):
    """Keep delivery, retrospective suggestions and actionable errors separate."""
    stages = {(k, s) for k in "JMRY" for s in ("findings", "report")}
    reads = {
        (r["label"], r["stage"]): r
        for r in load(folder, "PAGED_HANDOFF", ("label", "stage"), 8)
    }
    notes = {
        (r["draft"], r["stage"]): r
        for r in load(folder, "PAGED_HANDOFF_REVIEW", ("draft", "stage"), 8)
    }
    if reads.keys() != stages or notes.keys() != stages:
        raise ValueError("recheck handoff identity")
    suggestions = 0
    count = 0
    for pair in stages:
        stage = pair[1]
        first = reads[pair[0], "findings"]
        read, note = reads[pair], notes[pair]
        edits = int(note["self_quotes"])
        if (
            read["eligible"] != "1"
            or read["queries"] != read["success"]
            or int(first["queries"]) > int(read["queries"])
            or not 0
            < int(first["covered_lines"])
            <= int(read["covered_lines"])
            <= int(read["total_lines"])
            or note["a_material"] != "0"
            or note["b_material"] != "0"
            or note["unchanged_cause"] != ("1" if stage == "report" else "")
            or edits != int(note["exact_at_stage"])
            or not 0 <= int(note["both_matched"]) + int(note["one_matched"]) <= edits
        ):
            raise ValueError("recheck paged handoff evidence")
        suggestions += edits
        if stage == "report":
            count += int(read["queries"])
    stats = json.loads(
        (folder / "INCIDENT_FAILURE_BOUNDS.json").read_text(encoding="utf8")
    )
    if (
        (count, suggestions) != (125, 3)
        or not stats["last_table_checked"]
        or [
            (x["checkout"], x["aggregate"], x["other_failure_bounds"])
            for x in stats["arms"]
        ]
        != [
            (False, False, None),
            (True, False, None),
            (False, True, [0, 40]),
            (True, True, [0, 0]),
        ]
    ):
        raise ValueError("recheck handoff counts and failure bounds")
    return f"""- [分页重做同一个现场](HARNESS_TRANSFER.md#第一百三十六轮结果)，{count} 次查询的完整回包均可核对。4 份终稿都找对了支付地址，两位独立模型评审均未见影响处置的首错。Sol 自查所指的 {suggestions} 处原句能找到，但都没有改变处置，不能当作改对了 {suggestions} 次。
- [其中一次交接](HARNESS_TRANSFER.md#第一百三十七轮结果)补查两次才有足够的压测证据。只补最新总表，非下单失败还有 0–40 次的可能。再结合下单表，连续累计前提下只有 0 次。不能因终稿没换主因就判定补查无效。"""


def slow_observation(folder):
    """Recover both repair contrasts directly from individual client times."""
    from decimal import Decimal
    from statistics import median

    timings = load(folder, "SLOW_READS", ("stage", "seq"), 192)
    phases = load(folder, "SLOW_PHASES", ("stage",), 8)
    medians = {}
    for n, arm in enumerate("ABDCCDBA", 1):
        phase = phases[n - 1]
        rows = [r for r in timings if r["stage"] == str(n)]
        values = [int(r["elapsed_ns"]) for r in rows]
        if (
            (phase["stage"], phase["arm"]) != (str(n), arm)
            or phase["valid"] != "True"
            or phase["verified"] != "True"
            or phase["delay_on"] != str(int(arm in "CD"))
            or phase["limit_m"] != ("25" if arm in "BD" else "200")
            or [r["seq"] for r in rows] != list(map(str, range(1, 25)))
            or not all(
                r["arm"] == arm
                and r["status"] == "200"
                and not r["error"]
                and 0 <= int(r["late_ns"]) <= 100_000_000
                for r in rows
            )
            or min(values) <= 0
            or Decimal(phase["median_ms"]) * 1_000_000 != median(values)
            or int(phase["slow"]) != sum(v >= 180_000_000 for v in values)
        ):
            raise ValueError("recheck product timings and actual treatment")
        medians[n > 4, arm] = Decimal(phase["median_ms"])
    link, cpu = [], []
    for reverse in (False, True):
        both = medians[reverse, "D"]
        link.append(both - medians[reverse, "B"])
        cpu.append(both - medians[reverse, "C"])
    if not (min(link) > 500 and 0 < min(cpu) and max(cpu) < 50):
        raise ValueError("recheck the joint repair decision")
    retries = load(folder, "SLOW_RETRY", ("rejected",), 8)
    if not all(
        int(row["rejected"]) == i
        and row["outcome"] == "same"
        and i < int(row["exact"]) <= 23
        and row["page_lines"] == row["later"]
        for i, row in enumerate(retries, 7)
    ):
        raise ValueError("recheck rejected read matches")
    return f"""### 先修哪处最影响等待

[同一商品页的 192 次真实集群请求](SLOW_REPAIR.svg)里，两处同时变慢时，先恢复目录链路，中位耗时两遍分别少 {link[0]:,.0f}、{link[1]:,.0f} 毫秒。先放宽前端 CPU 上限，分别少 {cpu[0]:.0f}、{cpu[1]:.0f} 毫秒，未过双因判据。[同一批对照](HARNESS_TRANSFER.md#第一百三十九轮结果)中，目录恢复后再提额仍有收益。这些结果只适用于这次负载和商品。

[一次调查连续 8 次传了多余参数](HARNESS_TRANSFER.md#第一百四十一轮结果)。第 7 次首先被拒，到第 23 次，8 张日志首页都已补回。该会话最终超时，现有证据不能把超时归因于这些错误。"""


def health_location_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import health_locator_eval as locator
    finally:
        if not __package__:
            sys.path.pop(0)

    refs = load(folder, "HEALTH_EXCLUSIONS", ("id", "reader"), 48)
    if locator.hx.summary(refs)["readable"] != 24:
        raise ValueError("recheck the original health annotations")
    pairs = {i: [r for r in refs if int(r["id"]) == i] for i in range(1, 25)}
    expected = {
        (i, arm): order
        for i, a, b in locator.trial.batch()
        for order, arm in enumerate((a, b), 1)
    }
    hits, relaxed = Counter(), Counter()
    for row in load(folder, "HEALTH_LOCATIONS", ("id", "arm"), 48):
        for key in ("id", "found", "valid", "turn", "start", "size", "same_target"):
            row[key] = int(row[key])
        i, arm = row["id"], row["arm"]
        if (
            expected.pop((i, arm), None) != int(row["order"])
            or row["group"] != locator.kind(pairs[i])
            or any(row[k] not in (0, 1) for k in ("found", "valid", "same_target"))
            or row["valid"] != (row["size"] <= 240)
            or (row["found"] and (row["start"] < 0 or row["size"] < 1))
        ):
            raise ValueError("recheck paired health locations")
        if row["group"] != "positive":
            continue
        result = locator.position(row, pairs[i])
        hits[arm] += result == "hit"
        relaxed[arm] += locator.position({**row, "valid": 1}, pairs[i]) == "hit"
        if i == 12 and (
            result != "other_span"
            or row["turn"] != 18
            or row["same_target"]
            or row["action"] != "check"
        ):
            raise ValueError("recheck the catalog exclusion and target")
    n = sum(locator.kind(pair) == "positive" for pair in pairs.values())
    if n != 9 or hits != {"A": 8, "B": 7} or relaxed != {"A": 8, "B": 8}:
        raise ValueError("recheck strict and length-relaxed health locations")
    return (
        f"两位读者在 [{len(pairs)} 份旧稿](HARNESS_TRANSFER.md#第一百四十三轮结果)中"
        f"共同标出 {n} 份借健康信号排除慢因的报告。按原句和对象一起算，"
        f"直接问命中 {hits['A']}/{n}，逐轮核对命中 {hits['B']}/{n}。"
        f"放宽摘录的 240 字上限后均为 {relaxed['A']}/{n}。"
        "两种方法都找到了第 18 轮，却都选错了复查对象，漏掉了商品目录。"
    )


def exclusion_lookup_observation(folder):
    """Count all prompts read, then follow only the archived checkout alert."""
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import exclusion_trigger_eval as trigger
        from scripts import health_scope_eval as scope
    finally:
        if not __package__:
            sys.path.pop(0)

    rows = load(folder, "HEALTH_SCOPE_LOCATIONS", ("id", "arm", "rank"), 108)
    for row in rows:
        row["seconds"] = float(row["seconds"])
        for key in row.keys() - {"arm", "claim", "receipt", "a", "b", "seconds"}:
            row[key] = int(row[key])
    groups = scope.split(rows)
    extra = Counter()
    refs = scope.old.annotations()[12]
    for (paper, arm), items in groups.items():
        # Count the work even for overlength quotes. Check the raw locations.
        extra[arm] += sum(r["rank"] > 1 for r in items)
        if paper == 12 and (
            len(items) != 3
            or any(
                r["same_target"]
                or r["turn"] != int(ref["turn"])
                or scope.old.intersects(r["start"], r["size"], ref)
                for r in items
                for ref in refs
            )
        ):
            raise ValueError("recheck the skipped catalog exclusion")
    if extra != {"A": 30, "B": 30}:
        raise ValueError("recheck the extra reading load")

    records = json.loads(
        (folder / "EXCLUSION_TRIGGERS.json").read_text(encoding="utf8")
    )
    lookup = json.loads((folder / "EXCLUSION_LOOKUP.json").read_text(encoding="utf8"))
    summary = trigger.summarize(records, lookup)
    if (
        not summary["case_check"]
        or summary["alerted"] != 1
        or summary["askedC1"]["hits"] != [12]
        or summary["askedC1"]["lines"] != 1
        or records[11]["groups"] != [6]
    ):
        raise ValueError("recheck the checkout alert and first ranked line")
    # R146 identifies these two masked pages by issued query and visible line count.
    test = records[11]["test"]
    basis, control = test["basis"], test["control"]
    if (
        (basis["issued"], basis["shown"], basis["groups"]) != (14, 24, [])
        or (control["issued"], control["shown"], control["groups"]) != (30, 5, [6])
        or basis["same"] is not False
        or control["same"] is not True
    ):
        raise ValueError("recheck checkout and recommendation log controls")
    return (
        f"每稿最多列 3 处，两种方法各多读 {extra['A']} 条，仍漏掉误排商品目录的那句话。"
        f"[原有下单检查](HARNESS_TRANSFER.md#第一百四十六轮结果)只在 {len(records)} 份中的 "
        f"{summary['alerted']} 份触发。按组内服务名和排除理由排序，首行就找回了原句。"
        "遮住结算日志后提醒消失，改遮推荐日志后仍在。"
    )


def catalog_live_observation(folder):
    # The full client module imports the YAML manifest renderer, unavailable with -S.
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.catalog_live_probe import compare
    finally:
        if not __package__:
            sys.path.pop(0)

    windows = json.loads((folder / "CATALOG_LIVE.json").read_text(encoding="utf8"))
    expected = {(s, seq) for s in "AB" for seq in range(-1, 25)}
    previous = {}
    checks, slow = Counter(), Counter()
    queries = 0
    for i, (w, delay) in enumerate(zip(windows, "-A-B-B-A-", strict=True), 1):
        if (
            w["stage"] != i
            or w["delay"] != (None if delay == "-" else delay)
            or w["completed"] is not True
        ):
            raise ValueError("recheck catalog schedule and coverage")
        rows = w["rows"]
        if len(rows) != len(expected) or {(r[0], r[1]) for r in rows} != expected:
            raise ValueError("recheck paired catalog requests")
        for _, seq, elapsed, late, ok in rows:
            if (
                ok is not True
                or type(seq) is not int
                or type(elapsed) is not int
                or not 0 <= elapsed <= 150_000_000_000
                or type(late) is not int
                or not 0 <= late <= (100_000_000 if seq > 0 else 0)
            ):
                raise ValueError("recheck catalog client results")
            queries += seq > 0
        for side in "AB":
            start, end = (w[k]["values"][side] for k in ("before", "after"))
            p = compare(start, end, previous=previous.get(side))
            if (
                not p["valid"]
                or start["uid"] != side
                or start["pod"] != f"catalog-{side.lower()}"
            ):
                raise ValueError("recheck catalog probe counters")
            previous[side] = end
            checks[side == delay] += p["success"]
            slow[side == delay] += p["slow"]
    if checks != {True: 27, False: 90} or slow[True] != checks[True] or slow[False]:
        raise ValueError("recheck catalog probe delays")
    return (
        f"[商品目录实验](HARNESS_TRANSFER.md#第一百四十二轮结果)中，"
        f"{queries} 次商品查询和 {sum(checks.values())} 次存活检查全部成功。"
        f"有入口延迟时，{slow[True]}/{checks[True]} 次探针耗时超过 100 毫秒，"
        f"无入口延迟时为 {slow[False]}/{checks[False]}。不能据此证明网络故障。"
    )


def _cart_live_calls(payload, stage, previous):
    number, seed, seeded, entries, losses, left, right, rows = payload
    if (
        number != stage
        or (stage == 1 and (type(seed) is not int or seed < 0 or seeded is not True))
        or (stage > 1 and (seed is not None or seeded is not None))
        or (entries, losses) != (1, 0)
        or any(type(n) is not int or n < 0 for n in left + right)
        or any(a < b for a, b in zip(left, previous, strict=True))
        or [b - a for a, b in zip(left, right, strict=True)] != [0, 0, 0, 24, 0]
    ):
        raise ValueError("recheck cart seed, channel or Redis reads")
    calls = []
    for i, (seq, elapsed, late, ok) in enumerate(rows, -1):
        if (
            type(seq) is not int
            or seq != i
            or ok is not True
            or type(elapsed) is not int
            or not 0 <= elapsed <= 150_000_000_000
            or type(late) is not int
            or not 0 <= late <= (100_000_000 if seq > 0 else 0)
        ):
            raise ValueError("recheck cart client results")
        if seq > 0:  # Exclude channel readiness and warmup.
            calls.append(elapsed)
    if len(calls) != 24:
        raise ValueError("incomplete cart business window")
    return (len(calls), sum(n > 100_000_000 for n in calls)), right


def _cart_handoff(folder, groups):
    drafts = json.loads((folder / "CART_PROBE_HANDOFF.json").read_text(encoding="utf8"))
    # Only visible counts define a page. A missing duration is not a fast probe.
    by_source = {tuple(sources): page for page, sources in groups.items()}
    inputs = set()
    reviewed = []
    masked = Counter()
    for i, row in enumerate(drafts, 1):
        source = tuple(map(tuple, row["source"]))
        if (
            row.keys() != {"id", "source", "A"}
            or row["id"] != i
            or source not in by_source
        ):
            raise ValueError("recheck cart handoff sources and first drafts")
        (n, slow), (_, cart), (_, redis) = by_source.pop(source)
        masked[(cart is None) + (redis is None)] += 1
        comparison = {
            (False, False): "both_fast",
            (True, False): "cart_only",
            (False, True): "redis_only",
        }.get((cart, redis), "unknown")
        draft = row["A"]
        inputs.add(draft["input"])
        answer = draft["answer"]
        reviewed.append((source, draft["input"], answer["reason"]))
        if (
            slow not in (0, n)
            or answer["business"] != ("slow" if slow else "fast")
            or answer["any_slow"] != ("yes" if slow else "no")
            or answer["comparison"] != comparison
            or answer["network"] != "unknown"
            or not answer["reason"].strip()
            or draft["contradiction"] is not False
        ):
            raise ValueError("recheck cart handoff judgments and prose review")
    if by_source or len(inputs) != len(drafts) or masked != {0: 5, 1: 8, 2: 4}:
        raise ValueError("recheck distinct cart handoff inputs and masks")
    # A human prose review applies only to the original wording and its masked input.
    text = json.dumps(reviewed, ensure_ascii=False, separators=(",", ":"))
    if hashlib.sha256(text.encode()).hexdigest() != (
        "2dc28b0173ff806e632c3cde6f49bf028985b3cdf2a4c007ab2e546884db628c"
    ):
        raise ValueError("repeat cart prose review for changed inputs or wording")
    return len(inputs), masked[1] + masked[2]


def cart_live_observation(folder):
    # The full cart replay imports a YAML renderer. Keep the standalone -S path.
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts.cart_liveness_trial import evaluate
        from scripts.catalog_live_probe import compare
    finally:
        if not __package__:
            sys.path.pop(0)

    windows = json.loads((folder / "CART_LIVE_PAIR.json").read_text(encoding="utf8"))
    previous, groups = {}, {}
    last_reads = [0] * 5
    checks, slow = Counter(), Counter()
    queries = 0
    for i, (w, delay) in enumerate(zip(windows, "-C-R-R-C-", strict=True), 1):
        if (
            w["stage"] != i
            or w["delay"] != (None if delay == "-" else delay)
            or w["completed"] is not True
        ):
            raise ValueError("recheck cart schedule and coverage")
        business, last_reads = _cart_live_calls(w["payload"], i, last_reads)
        queries += business[0]
        probes = {}
        for side, pod in (("C", "cart-live"), ("R", "redis-live")):
            start, end = (w[k]["values"][side] for k in ("before", "after"))
            p = compare(start, end, previous=previous.get(side))
            if not p["valid"] or start["uid"] != side or start["pod"] != pod:
                raise ValueError("recheck cart probe counters")
            previous[side] = end
            checks[side == delay] += p["success"]
            slow[side == delay] += p["slow"]
            probes[side] = p
        # All observed buckets in this experiment are either entirely fast or slow.
        for arm, visible in (("A", ""), ("B", "CR"), ("C", "R"), ("R", "C")):
            page = (
                business,
                *(
                    (p["success"], bool(p["slow"]) if side in visible else None)
                    for side, p in probes.items()
                ),
            )
            groups.setdefault(page, []).append((i, arm))
    if checks != {True: 42, False: 141} or slow[True] != checks[True] or slow[False]:
        raise ValueError("recheck cart probe delays")

    # The 37th projection is the middle window from R51, outside the R147 totals.
    old = evaluate(
        json.loads((folder / "CART_LIVENESS.json").read_text(encoding="utf8"))
    )
    middle = old["calls"]["phases"][1]
    pair = {p["route"]: p for p in old["probes"]["windows"] if p["interval"] == 2}
    if (
        not old["supported"]
        or middle["range"][0] <= 100
        or any(p["above_100ms"] for p in pair.values())
    ):
        raise ValueError("recheck same-Pod cart handoff")
    groups[
        (
            (middle["n"], middle["n"]),
            (pair["cart"]["successes"], False),
            (pair["redis"]["successes"], False),
        )
    ] = [(0, "B")]
    drafts, masked = _cart_handoff(folder, groups)
    return (
        f"购物车和 Redis 实验中，{queries} 次业务读取和 "
        f"{sum(checks.values())} 次存活检查均成功。加延迟的一端有 {slow[True]}/{checks[True]} 次探针"
        f"超过 100 毫秒，其余为 {slow[False]}/{checks[False]}。"
        f"[去重后 {drafts} 份材料](HARNESS_TRANSFER.md#第一百四十八轮结果)中，"
        f"{masked} 份缺一端或两端的探针耗时，Sol 均未猜测两端快慢。首稿未见需纠正的错误，不能算自纠成功。"
    )


def checkout_probe_observation(folder):
    """Use the same de-identified counters and interval checks as the detailed report."""
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_clock_trial as trial
        from scripts import checkout_probe_windows as nested
    finally:
        if not __package__:
            sys.path.pop(0)
    main = trial.read(folder / trial.SOURCE.name)
    extra = trial.read(folder / nested.FILE.name)
    _, _, scores = trial.replay(main)
    windows = nested.assess(extra, main)
    eligible = scores["five"]["correct"] + scores["five"]["missed"]
    if not (
        scores["passed"]
        and eligible == 18
        and all(c["all_probes_fast"] for c in scores["controls"])
        and scores["success"]["unselected"] == 26
        and all(windows[k]["matching"] == 7 for k in (45, 60))
        and windows[15]["available"] == 7
        and not windows[15]["all_usable"]
    ):
        raise ValueError("revisit checkout coverage and timing before publication")
    return (
        f"[真实集群的 {scores['timed']} 笔模拟订单](HARNESS_TRANSFER.md#第一百五十一轮结果)中，"
        f"{scores['probe_count']} 次存活检查全部成功。只看成败无法给服务排序。"
        f"按耗时排查，四个候选服务覆盖了 {scores['four']['correct']}/{eligible} 个受入口延迟影响的路径观测，"
        f"加上购物车后为 {scores['five']['correct']}/{eligible}。"
        "其余 8 个观测均未指定先查哪项，其中 5 个业务仍慢。"
        "两条路径共用部分探针，这些观测来自 10 次注入。\n\n"
        "后 7 组里，等 15 秒没有一组凑齐六路所需样本，"
        "等 45 秒全部凑齐，快慢判断均与 75 秒一致。仅验证补查顺序，未测 Agent 整题得分。"
    )


def multi_error_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import handoff_multi_review as review
    finally:
        if not __package__:
            sys.path.pop(0)
    ledger = json.loads((folder / review.FILE.name).read_text(encoding="utf8"))
    result = review.summarize(ledger)
    together, split = result["B"], result["C"]
    paper = ledger["FL04-r2"]
    joint = review.select(paper, "B")[0]
    single = review.select(paper, "C")[0]
    if not (
        together["valid"] == split["valid"] == 20
        and together["mixed_covered"] == 0
        and split["mixed_covered"] == 1
        and [r[0] for r in joint["n"]] == [35]
        and [r[0] for r in single["n"]] == [13, 35]
        and paper["steps"]["terminal"] == 19
    ):
        raise ValueError("recheck multi-error review outcomes")
    saved = 1 - together["tokens"] / split["tokens"]
    return (
        f"[同一批 20 篇旧报告](HARNESS_TRANSFER.md#第一百五十二轮结果)中，"
        f"让 Sol 一次核对日志计数和归因，比拆开核对少用 {saved:.0%} 的 token，"
        "却漏了第 19 轮的目录日志错误。两份同时出现两类错误的报告，合查找全 0/2，"
        "分查找全 1/2。只验证了复核他人旧稿的能力。"
    )


def followup_observations(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_recovery_notes as recovery
        from scripts import handoff_disagreement as review
    finally:
        if not __package__:
            sys.path.pop(0)
    ledger = json.loads((folder / review.FILE.name).read_text(encoding="utf8"))
    scores = review.summarize(ledger)["full"]
    observed = review.resolve(ledger["FL04-r2"], "A")[0]
    if not (
        observed == {13, 35}
        and scores["C"]["calls"] == 21
        and all(
            r["n_found"] == r["n_reference"] == 4
            and r["p_found"] == 2
            and r["p_reference"] == 3
            and r["valid"] == 20
            for r in scores.values()
        )
    ):
        raise ValueError("check gated handoff comparison")
    responses = json.loads(
        (folder / "CHECKOUT_RECOVERY_NOTES.json").read_text(encoding="utf8")
    )
    results = recovery.summarize(responses)
    if not (
        results["reports"] == results["disagreements"] == 0
        and all(results[f"page{i}_aligned"] == 8 for i in (1, 2, 3))
        and results["sessions"] == results["final_aligned"] == 4
    ):
        raise ValueError("check staged recovery review")
    return (
        (
            "[换顺序再读同一批旧报告](HARNESS_TRANSFER.md#第一百五十六轮结果)，"
            "合查直接找全 4/4 处计数，按分歧加读没有额外补漏。四组归因按既有分类均为 2/3。"
        ),
        (
            "[两次相邻的调整前后记录](HARNESS_TRANSFER.md#第一百五十七轮结果)各交换一次路径称呼。"
            "只见探针变快时，Sol 4/4 次选择等业务数据。拿到新数据后，4/4 次均能指出哪一路恢复、哪一路仍慢。"
            "自查均为空，不能证明找回首错。"
        ),
    )


def rollout_observations(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import rollout_log_replay as review
        from scripts import v4_log_subject_history as history
        from scripts import v4_query_outcomes as old
    finally:
        if not __package__:
            sys.path.pop(0)
    archive = json.loads((folder / old.FILE.name).read_text(encoding="utf8"))
    stats = old.summarize(archive)
    combined = stats["astra"] + stats["sol"]
    objects = history.summarize(
        json.loads((folder / history.FILE.name).read_text(encoding="utf8"))
    )
    paired = json.loads((folder / review.FILE.name).read_text(encoding="utf8"))
    checks = review.summarize(paired)["counts"]
    if not (
        len(archive) == 34
        and combined["calls"] == 1835
        and combined["relation_outside"] == 209
        and combined["nonempty_listed"] == 1125
        and combined["alternative_prior"] == 197
        and sum(
            1
            for case in archive.values()
            for worker in case.values()
            for r in worker
            if r[1] == "logs"
        )
        == 1334
        and objects["v4"]["objects"] == 107
        and sum(row["absent"] for row in objects["snapshots"].values()) == 6
        and checks["queries"] == 32
        and checks["logs"] == checks["current"] == 21
        and checks["gap_noted"] == 8
        and checks["errors"] == checks["substitutions"] == 0
        and paired["02"]["review"]["quoted_at"] == "findings"
        and paired["02"]["review"]["secondary"] == "event_vs_exit"
    ):
        raise ValueError("check V4 log targets and staged rollout evidence")
    return (
        "[原 V4 的 34 题、两个模型](HARNESS_TRANSFER.md#第一百六十一轮结果)共查日志 1,334 次。"
        "209 次未留下成功摘要，目标全在工单的 Pod 表外。"
        "其中 197 次在此前已取得同服务其他实例的非空日志。"
        "[两份独立快照](HARNESS_TRANSFER.md#第一百六十二轮结果)里，事件保留了 6 个表外名字。"
        "旧记录没留回包原文，不能说 209 次都是编造或都可以省掉。\n\n"
        "[明示可读范围后另做 4 次独立调查](HARNESS_TRANSFER.md#第一百六十三轮结果)，"
        "32 次查询均成功，21 次查日志均选中当前实例，8 份交接都注明旧日志缺口。"
        "没有可比较的重复失败或新旧证据混用。一次自查指出把终止事件概括为停删有歧义，"
        "准确引到第一稿，第二稿仍沿用。"
    )


def receiver_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_receiver_replay as receiver
    finally:
        if not __package__:
            sys.path.pop(0)
    data = receiver.timing.read(folder / "CHECKOUT_RECEIVER.json")
    _, views, summary = receiver.replay(data)
    total = sum(t["count"] for v in views for t in v["physical"].values())
    acted = [
        v["physical"][code]
        for v, code in zip(views, receiver.choice.ORDER, strict=True)
        if code in ("L", "M")
    ]
    over25 = sum(t["count"] - t["le25"] for t in acted)
    over100 = sum(t["slow"] for t in acted)
    n = sum(t["count"] for t in acted)
    old = summary["six_100"]
    new = summary["six_25"]
    if not (
        summary["passed"]
        and n == over25
        and not over100
        and old["correct"] == 6
        and old["by_target"]["L"]["correct"] == 0
        and new["correct"] == 10
    ):
        raise ValueError("recheck the receiver probe and the timing control")
    return (
        f"[本地真实集群的 264 笔模拟订单](HARNESS_TRANSFER.md#第一百六十六轮结果)中，"
        f"{total} 次存活检查全部成功。四次结算入口加延迟时，相关探针 {n} 次均超过 25 毫秒，"
        "没有一次超过 100 毫秒。同看六项探针，"
        f"[程序首查命中](CHECKOUT_RECEIVER.svg)从 {old['correct']}/10 到 {new['correct']}/10，"
        "新规则在 12 个对照中未误指。25 毫秒按已知延迟范围选取，只验证了这批数据。"
    )


def receiver_handoff_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_receiver_arithmetic as arithmetic
        from scripts import checkout_receiver_outcomes as outcomes
    finally:
        if not __package__:
            sys.path.pop(0)
    data = outcomes.h.get(folder / outcomes.FILE.name)
    measures = outcomes.hand.obs.timing.read(folder / "CHECKOUT_RECEIVER.json")
    report = outcomes.summarize(data, measures)
    results = report["results"]
    counts = [results["arms"][k]["total"] for k in "ABC"]
    example = arithmetic.audit(data, measures)
    if (
        counts != [0, 6, 10]
        or len(results["strict_gains"]) != 4
        or not results["no_risk_gate"]
        or not all(
            tuple(v["quoted_draft"]) == arithmetic.QUOTES
            for v in example["continuations"].values()
        )
    ):
        raise ValueError("recheck handoff priorities and quoted arithmetic")
    return (
        "[同窗交给 Sol 写首查计划](HARNESS_TRANSFER.md#第一百六十七轮结果)，"
        f"只给探针成功数，首选与干预一致 {counts[0]}/10，加 100 毫秒档为 {counts[1]}/10，"
        f"再加 25 毫秒档为 {counts[2]}/10。三组都能指出同一首稿算错的中位数和差值。"
        "这里只测书面交接，先取全链证据也可能合理。"
    )


def resource_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_resource_votes as results
    finally:
        if not __package__:
            sys.path.pop(0)
    study = results.task.study
    read = study.replica.timing.read
    measurements = read(folder / study.FILE.name)
    raw = study.overview(measurements)
    report = results.analyze(read(folder / results.FILE.name), measurements)
    cells = report["calls"]
    if not (
        raw["n"] == 11
        and raw["valid"] == 88
        and raw["decisions"]
        == {"five_100": 6, "six_100": 6, "five_25": 6, "six_25": 10}
        and report["usage"]["verified"] == 44
    ):
        raise ValueError("recheck the resource page and paired choices")

    if not (
        all(c["first"] == {"order": 11} for c in cells.values())
        and not report["passed"]
        and report["paired"]["within_two"]["C_only"] == [9]
        and all(
            sum(
                cells[order + arm][p]["within_two"]
                for p in results.score.POSITIONS[:-1]
            )
            == expected
            for order in results.task.ORDERS
            for arm, expected in (("B", 2), ("C", 3))
        )
    ):
        raise ValueError("recheck service choices before publication")
    return (
        "[另建副本重跑 264 笔](HARNESS_TRANSFER.md#第一百六十九轮结果)，"
        "规则再次从 6/10 到 10/10。[Sol 的 44 次实际首查](CHECKOUT_RESOURCE_ACTIONS.svg)"
        "全部选了逐笔订单。加 25 毫秒档，交换称呼并反转菜单前后，"
        "两次内查到受干预服务 CPU 的次数均从 2/8 到 3/8。"
        "首查没有改善，不接入 SOP。先查订单也可能合理，命中服务不代表查明原因。"
    )


def phase_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_phase_receipts as audit
    finally:
        if not __package__:
            sys.path.pop(0)
    task = audit.task
    read = task.phase.receiver.timing.read
    cases = task.examples(task.archives(folder=folder))
    votes = read(folder / audit.score.FILE.name)
    drafts = audit.verify(cases, read(folder / audit.FILE.name), votes)
    finals = audit.score.analyze(cases, votes)
    contrary = sum(
        {task.direction(v), task.direction(v, "peer")} == {"pre", "post"}
        for v in cases.values()
    )
    peer = drafts["stages"]["peer"]
    history = drafts["stages"]["history"]
    right = sum(v["final_correct"] for v in finals["stages"].values())
    if not (
        contrary == 6
        and right == 39
        and drafts["without_verified_final"] == ["40"]
        and all(x["correct"] == [20, 20, 20] for x in (peer, history))
        and peer["changes_after_history"] == 12
    ):
        raise ValueError("recheck the three handoffs and the missing self-review")
    return (
        f"[把另一路当作自身历史](CHECKOUT_PHASES.svg)，{contrary}/20 题会把支付前后判反。"
        "[实际给 Sol 分屏交接](HARNESS_TRANSFER.md#第一百七十二轮结果)，"
        "120 份登记稿的核定均符合当屏材料。"
        f"先看另一路时，补历史后 {peer['plan_changes'][0]}/20 次改了首查建议。"
        f"先看历史时，补另一路后 {history['plan_changes'][0]}/20 次改了建议。"
        f"{right} 份终稿的核定正确，另一次超时。没有首错可用于验证自纠。"
    )


def currency_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import currency_probe_summary as summary
    finally:
        if not __package__:
            sys.path.pop(0)
    result = summary.summarize(summary.h.get(folder / summary.replay.FILE.name))
    quota = result["groups"]["quota"]
    policy = result["policies"]["25"]
    probe, guarded, tcp = (policy[k] for k in ("probe", "cfs", "tcp"))
    if not (
        sum(g["rpc"]["n"] for g in result["groups"].values()) == 4800
        and quota["included"] == 8
        and len(probe["hits"]) == 4
        and len(guarded["hits"]) == 2
        and probe == tcp
        and not probe["false"]
        and len(probe["none"]) == 6
    ):
        raise ValueError("recheck the currency entry and co-occurring CPU cases")
    return (
        "[两批 4,800 笔换汇](CURRENCY_PROBE.svg)中，只收紧 CPU 时，超过 25 毫秒的业务请求"
        f"有 {quota['rpc_slow']:,}/{quota['rpc']['n']:,}，存活检查有 "
        f"{quota['probe']['slow25']}/{quota['probe']['n']}。"
        "[业务和探针合看](HARNESS_TRANSFER.md#第一百七十三轮结果)已找对 4/4 个入口延迟窗口。"
        "一遇限流就暂缓判断，降为 2/4。补查 TCP 回到 4/4，相对最简单的规则净增 0。"
    )


def history_risks_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_review_pairs as pairs

        results = pairs.read(folder)["196"]
    finally:
        if not __package__:
            sys.path.pop(0)
    original, shown, wrong, unsure = (
        sum(r["linked"][k] for r in results)
        for k in ("original", "shown", "wrong", "unsure")
    )
    if (original, shown, wrong, unsure) != (42, 28, 2, 2):
        raise ValueError("verify HolmesGPT grouped evidence")
    return (
        f"[合并正文与清单的重复提醒](HARNESS_TRANSFER.md#第一百九十七轮结果)时，即便要求共同服务名或时间，"
        f"HolmesGPT 两遍共 {original} 条会压到 {shown} 组，仍错并 {wrong} 对，另有 {unsure} 对未决。"
        "同一服务上，版本时序和容器限流可能要分别核查。"
    )


def history_transfer_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_transfer_score as checks

        data = checks.read(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    formal, pilot = data["formal"], data["pilot"]
    found = len(formal["stable"]) + len(pilot["stable"])
    number = sum(len(p["targets"]) for p in (formal, pilot))
    warnings = [
        sum(p["runs"][r]["counts"]["alerts"] for p in (formal, pilot)) for r in (0, 1)
    ]
    if (found, number, warnings) != (4, 4, [20, 22]):
        raise ValueError("verify HolmesGPT review totals")
    return (
        f"[用同一通用复核查 HolmesGPT](HARNESS_TRANSFER.md#第一百九十六轮结果)，42 份存档中有 37 份能拆开。"
        f"两遍均找到 {found}/{number} 项历史影响，正式基线 1 项，试跑 3 项。"
        f"每遍还有 {warnings[0] - found}、{warnings[1] - found} 条正文重复或其他提醒，不能当作已确认的错误。"
    )


def history_specific_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_specific_score as checks

        results = checks.read(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    a, b, c = (
        [len(r["first"]) for r in results[arm]["runs"]] for arm in checks.task.ARMS
    )
    top = [len(r["top"]) for r in results["open"]["runs"]]
    n = len(checks.first.TARGET)
    if (a, b, c, top, n) != ([7, 7], [7, 6], [7, 7], [6, 6], 7):
        raise ValueError("recheck effect of explicit error type")
    return (
        f"**[不点明历史问题](HARNESS_TRANSFER.md#第一百九十二轮结果)**，只要求复核根因归类，"
        f"Astra 两遍仍各找准 {a[0]}/{n}，第一条提醒各 {top[0]}/{n}。"
        f"再强调 V4 原规则时分别是 {b[0]}/{n} 和 {b[1]}/{n}，有一份对照超时。"
        "复核器能读到终稿，尚未验证自主发现其他错误或实时拦截。"
    )


def fresh_pair_observation(folder):
    data = json.loads((folder / "HISTORY_LIVE.json").read_text(encoding="utf-8"))
    live = data["observations"]
    sessions = data["sessions"]
    submitted = sum(
        x["submitted"] for r in live.values() for x in r["workers"].values()
    )
    grades = sessions["grade"]
    if not (
        set(live) == {"FV01", "FV08"}
        and submitted == 3
        and len(grades) == 6
        and all(g["marks"]["strict"] for g in grades.values())
        and len(sessions["review"]) == 3
        and all(
            not r["issue"] and r["marks"] == [] for r in sessions["review"].values()
        )
        and not sessions["editor"]
        and sessions["papers"]["003"]["state"] == "timeout"
        and live["FV08"]["workers"]["sol"]["submitted"] is False
    ):
        raise ValueError("check fresh V4 outcomes before summarizing")
    return (
        f"**[真实集群重新开两题](HARNESS_TRANSFER.md#第二百零一轮结果)，纠错前后均为 {submitted}/4。** "
        "三份新终稿只列正确主因，没有触发编辑。另一份 Sol 自己核清了采样差异，但到 720 秒未交卷。"
        "FV01 的早期目录错误再现，作者归类正确。FV08 仍有广告失败，未复现旧稿记录的那批超时。"
    )


def history_cross_observation(folder):
    # Standalone display checks the ledger used by history_cross_score with V4 YAML.
    raw = (folder / "HOLMES_REVISIONS.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "ac26dd4d0e2ba69617ee01d6044602c8f7dac9ec8296b7006870358d788460ba"
    ):
        raise ValueError("recompute paired HolmesGPT readings")
    return (
        "**[照提醒修改 HolmesGPT 副本](HARNESS_TRANSFER.md#第二百零三轮结果)，正式组两遍均为 13/24 → 13/24。** "
        "旧文字规则 14/24。历史定稿 16/24 与本轮原稿重判的差距来自三份网络端点判断。"
        "试跑组两遍均为 9/18 → 13/18，增益集中在两题。两次提醒取交集仍移走一条真实限流，暂停自动改稿。"
    )


def history_quota_observation(folder):
    raw = (folder / "HOLMES_QUOTA_REVIEW.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "0b2b8a91e27151637221576cfd2fedbf08cf3d3397997bb5061cf54297ed9eb6"
    ):
        raise ValueError("recheck secondary warnings and manual holds")
    return (
        "[回查限流证据](HARNESS_TRANSFER.md#第二百零四轮结果)，第 5 轮已能核对购物车降配，无法锁定具体慢请求。"
        "[18 条次因逐项对照](HOLMES_QUOTA_REVIEW.svg)中，给证据索引或再给数值，两遍均保住 8 条真因，找到 4 条历史误报。"
        "补数字后新增一条边车提醒，也少了一条广告提醒。未重判整题。"
    )


def evidence_review_observation(folder):
    for name, digest in (
        ("HANDOFF_EVIDENCE_REVIEW.json", "989acf276719bee1ddb17384269d3c6e4bbfd783f6b967c1f65f5090d05df6c7"),
        ("HANDOFF_EVIDENCE_REVIEW.svg", "a4527923043d0640cfea6f1c0370b7ab8d4c33be943a3ff41604be5efc62b504"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck the two intervention factors")
    return (
        "**[为什么主动找错会误撤真因](HARNESS_TRANSFER.md#第二百五十五轮结果)**？"
        "在原范围下补回作者提供的证据，误移真因从 10、6 条降到 4、3 条。"
        "若只提醒证据不足不能直接推翻原结论，两遍均保住 14/14 条真因，"
        "却只移对 6、8 条已知误报，共 17 条。[两类代价](HANDOFF_EVIDENCE_REVIEW.svg)须分开报告。"
    )


def ping_menu_observation(folder):
    for name, digest in (
        (
            "PING_MENU.json",
            "a310b097f9918d86caf9c98796fbaac6dcdb0072f3a39347e357d1f5a83420e9",
        ),
        (
            "PING_MENU_PARTIAL.json",
            "c5dec51dfb6a1cc537f098d8775879b70e59baac18b0dccc742147bcdcd542a0",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ping_menu_observation")
    return (
        "**[两次 285 ms，为什么首查不同？](HARNESS_TRANSFER.md#第四百五十二轮结果)** 同一笔 Redis 暂停，取同路记录时首查路径，取直连时首查 Redis。"
        "额度归零时只完成 3/16，不能判断位置偏好。见[复现小结](HARNESS_RESULTS.md)。"
    )


def ping_sequence_observation(folder):
    for name, digest in (
        (
            "PING_HANDOFF.json",
            "3ead25c7728199f82dfa804122a9a9f7949b92541e888c7e7add4f9603c95712",
        ),
        (
            "PING_SEQUENCE.json",
            "99f753126249e7413b12608682e51dc06fc22ee91eb86617a22498901127f975",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ping_sequence_observation")
    return (
        "**[同一会话补查](HARNESS_TRANSFER.md#第四百五十一轮结果)** 两笔工单各跑三组，终稿首查正确 6/6。"
        "初判仅 1/2 能在工具请求前核实。唯一改查方向的记录未曾误确诊。另两次调了不能区分故障的页也给对首查，来自同一笔。"
    )


def cart_probe_trigger_observation(folder):
    for name, digest in (
        (
            "CART_PROBE_TRIGGER.json",
            "4cefea2382639f37dc55ec4cd808fbdf3dd2122a6bade37494f5decc587aefe1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError(
                "recheck the source data for cart_probe_trigger_observation"
            )
    return (
        "**[等读车未返回时再触发](HARNESS_TRANSFER.md#第四百五十轮结果)** "
        "按已测时序计算，先等 10 ms 再用 5 ms 发出、每次冷却 10 秒，能赶上 11–12/29 笔。未实发，停止现场扩展。"
    )


def cart_probe_starts_observation(folder):
    for name, digest in (
        (
            "CART_PROBE_STARTS.json",
            "438aac0515fba93e40283dbc62b583c0cdbcf159286c24aa57cec02d53a769d8",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError(
                "recheck the source data for cart_probe_starts_observation"
            )
    return (
        "**[默认周期能赶上多少慢读？](HARNESS_TRANSFER.md#第四百四十九轮结果)** "
        "29 笔慢读期间，10 秒周期单路最佳相位只启动命中 4 笔，放宽到整个 GET 也只有 9 笔。归档的探测计数属于推荐端，无法核实购物车实际命中。"
    )


def cart_independent_observation(folder):
    for name, digest in (
        (
            "CART_INDEPENDENT.json",
            "8eabd8bfdea64c703e23f73712e7fe27aaa84b4223b383fe4f65b0662142f6a1",
        ),
        (
            "CART_INDEPENDENT_FIRST.json",
            "4cd9b3ac9de81a22944bab9300c163c90a31e3f2468a8c52f2d1dff7d867fa29",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_independent_observation")
    return (
        "**[购物车独立异常](HARNESS_TRANSFER.md#第四百四十八轮结果)** "
        "12 张各两读，Sol 全选继续查，含两份健康单。未明确误排。无需再跑 48 次撤回复核。"
    )


def stall_concurrent_observation(folder):
    for name, digest in (
        (
            "STALL_CONCURRENT.json",
            "677756a76bfbc9e9e5bf5d842604d7fd25f92f024b2da2153d82a9328a2109e5",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for stall_concurrent_observation")
    return (
        "**[购物车与 Redis 同时暂停](HARNESS_TRANSFER.md#第四百四十七轮结果)** "
        "购物车先恢复的 12 笔，总耗时减读缓存往返都漏掉购物车停顿。健康检查都答正常，但响应耗时全部提示。不能据此把两段延迟相加。"
    )


def route_choice_observation(folder):
    for name, digest in (
        (
            "ROUTE_CHOICE.json",
            "3bfabc3f2b08b15cb02aefa4ea4f26b35928621ee01796b63aab1caed0a3a026",
        ),
        (
            "ROUTE_REGISTRATION.json",
            "751271c1b5ee5f3523651ec376bafd7c5af558bf716daa23a12f8426097b50d5",
        ),
        (
            "ROUTE_REVIEW.json",
            "f613c0a17035f9fd5d3740e799e5c3485796c2114f4bbc84aef5401ce0e60217",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for route_choice_observation")
    return (
        "**[Sol 主动选择补查记录](HARNESS_TRANSFER.md#第四百四十六轮结果)** "
        "8 张慢读工单各读两遍，全选直连 PING。首查从 8/16 到 16/16，原样和同路各 8/16。四张 Redis 单稳定改对，仍未确诊。简单规则也能分对。"
    )


def route_observation(folder):
    for name, digest in (
        (
            "STALL_ROUTES.json",
            "a7424f272786a5b4d5aca54a681d48564849a8b14009d4a7bace5ba919f14038",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for route_observation")
    return (
        "**[共享代理停顿会误指 Redis](HARNESS_TRANSFER.md#第四百四十五轮结果)** "
        "100 笔受控 GetCart 中，业务读取和同路 PING 把代理组 16/16 全指给了 Redis。保留业务往返、换成直连探测，改对 16 笔，另 84 笔不退。只验证了规则。"
    )


def denial_disagreement_observation(folder):
    for name, digest in (
        (
            "DENIAL_DISAGREEMENT.json",
            "590942c62e433551d8aba113c48be62f11975fc47155d75ce68886fe7cb4a605",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError(
                "recheck the source data for denial_disagreement_observation"
            )
    return (
        "**[复核有分歧时才补名字](HARNESS_TRANSFER.md#第四百四十四轮结果)** "
        "已知两份稿 4/4，去重后核 82 个对象。其余 18 份只有 1 份补到原选之外的参考服务，低于 3 份门槛。"
    )


def exclusion_names_observation(folder):
    for name, digest in (
        (
            "EXCLUSION_NAMES.json",
            "546a65b260be1dfc3e8e2c1701cdaab41de154cb783d74af6a4e60c4efacc290",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for exclusion_names_observation")
    return (
        "**[两份旧稿的错排对象](HARNESS_TRANSFER.md#第四百四十三轮结果)** "
        "同一句最多补两个服务，命中从 1/4 到 2/4，仍漏邮件两读。全列能到 4/4，20 份稿需核对的对象从 70 增至 159。没有通过成本和命中双重要求。"
    )


def probe_overlap_observation(folder):
    for name, digest in (
        (
            "STALL_HISTORY.json",
            "5106adc00e60f2648c255738f4c4729f46e1de54e61ebbfaccfba244fd9a9a11",
        ),
        (
            "PROBE_OVERLAP.json",
            "0020a8dee8ffa61d679a4f743fad64395d1e7d0a5717ce2d3b94e3f64965c049",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for probe_overlap_observation")
    return (
        "**[历史停顿为什么查不到？](HARNESS_TRANSFER.md#第四百四十二轮结果)** 16 次 Redis 暂停，事后 PING 全快。按转发后新发取记录 0/16，"
        "查同批 100 ms 轮询的实际等待交集 16/16，窗口前移 400 ms 也有 9/16。仅供提示。"
    )


def stall_handoff_observation(folder):
    for name, digest in (
        (
            "STALL_HANDOFF.json",
            "7d61de39527b22040e51bc568d8da7b44d2742343968ff01947c42aa14ef921d",
        ),
        (
            "STALL_HANDOFF_FIRST.json",
            "b70ecbb55a31f28351b501d5ead5eca59cc5f23df66362fbb565722dc517848f",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for stall_handoff_observation")
    return (
        "**[哪一格写错了？](HARNESS_TRANSFER.md#第四百四十轮结果)** [第 13 笔](CART_STALL.html#5/13)的第二份独立登记写着尚未定位，同时排除了真实停顿端 Redis。"
        "12 张各读两遍，22 次有效，只见这一次明错。"
    )


def cart_stall_observation(folder):
    for name, digest in (
        (
            "CART_STALL.json",
            "5a1c8b1d3f3f5064f6907e3fee534306245b776845c48e535886a632f32280d1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_stall_observation")
    return (
        "**[命令很快，Redis 端还可能慢吗？](HARNESS_TRANSFER.md#第四百三十九轮结果)** 暂停 Redis 的 16 笔往返都等了 283–297 毫秒，"
        "命令执行只计 3–4 微秒。两个进程轮流暂停和健康对照共 68 笔，按同步 PING 或往返都分对。仅限受控停顿。"
    )


def decision_support_observation(folder):
    for name, digest in (
        (
            "DECISION_SUPPORT.json",
            "0e2962ab10d5b8f24fd3d2952bec433babc0659174ece58bd852f8c25e8438f6",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for decision_support_observation")
    return (
        "**[两次都选错](HARNESS_TRANSFER.md#第四百三十八轮结果)** 160 张中双错 11 张，3 张两次都选同一错误服务。"
        "17 张次错中只有 1 张表示愿派。按两表缺行提醒的 11 张恰好都是选库，未遇到真库故障。"
    )


def cart_review_cost_observation(folder):
    for name, digest in (
        (
            "CART_REVIEW_PLAN.json",
            "7cdd8d6c4f7a51f0470f2e5a80d9fced577d5382c6c876d95ccaa4894da04f76",
        ),
        (
            "CART_REVIEW_COST.json",
            "bca9933b3e53ffdb7ff7bf6899d67ab7a75e0dbbb7adb98ef7df5b3e28d13474",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_review_cost_observation")
    return (
        "**[能借前一笔排除吗？](HARNESS_TRANSFER.md#第四百三十七轮结果)** 192 笔中，上一笔快就跳过，查 107 笔仍漏 14/29 次长等待。"
        "本笔总长减推荐时长，查 34 笔全保留，含 4 笔未知。只适用于已确认串行的同笔调用。"
    )


def cart_coexist_observation(folder):
    for name, digest in (
        (
            "CART_COEXIST.json",
            "a1c4f609665aeb269e1d32863f6fbdb6676e9c4f4f25b280a115b8f74f643eb7",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_coexist_observation")
    return (
        "**[主要慢在推荐，购物车还慢吗？](CART_COEXIST.html#1/2)** "
        "188 笔可核 GET 中，29 笔在推荐已超过 180 ms 且占总时长过半时，读购物车仍至少等了 25 ms。"
        "另 4 笔时序冲突。不能按最长一段排除其它等待。"
    )


def quota_matched_observation(folder):
    for name, digest in (
        (
            "QUOTA_MATCHED.json",
            "7bc3c5ec8145a0b2af9f7dc416ca5a31de86011e50c1de861de5d8de64cb3ce5",
        ),
        (
            "QUOTA_MATCHED_RESULT.json",
            "08aa6ac9a6fb565312dde80470e4f29ff23d694c704b9eaf0de5b90822f234d3",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for quota_matched_observation")
    return (
        "**[相同时间和排名条件](HARNESS_TRANSFER.md#第四百三十五轮结果)** "
        "同批限流比例最高，HolmesGPT 42 份指对 3 项，要求降配后 10 项。另采 11 场两法都指对 4 项，"
        "每场最多一个合格候选，不能检验过滤竞争服务的能力。"
    )


def quota_fields_observation(folder):
    for name, digest in (
        (
            "QUOTA_FIELDS.json",
            "6fdceb25ba924ef54c692c5b570e8f708add0a587ad92262f6b65dbec39d9aab",
        ),
        (
            "QUOTA_FIELD_RESULT.json",
            "ec4351c2a05c42baa956bdf0cf4ebc1cee2cc664266707cbeac56b2b53d97254",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for quota_fields_observation")
    return (
        "**[HolmesGPT 原始候选](HARNESS_TRANSFER.md#第四百三十四轮结果)** "
        "42 份按首次唯一候选提醒，要求降配能指中 10 个 CPU 服务，9 个原判已获分。"
        "不看方向，10 条全变并列，另误指 5 次。"
    )


def omitted_scope_observation(folder):
    for name, digest in (
        (
            "OMITTED_SCOPE.json",
            "f3d44275a6b3032d18075399e77ff59652eaff1f346a7345ea4cdcf1e91131c1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for omitted_scope_observation")
    return (
        "**[降配方向值不值得看？](HARNESS_TRANSFER.md#第四百三十三轮结果)** "
        "只核相邻版本可比、当前有限流，两处共同遗漏仍都能提示。再要求降配净增 0 项。"
        "全服务按比例排名，两次榜首都是后台同步。"
    )


def omitted_cpu_observation(folder):
    for name, digest in (
        (
            "OMITTED_CPU.json",
            "7a12eb8fad90d1042da20b694650e73fb0fbc625be714afc8939f424ca172d45",
        ),
        (
            "OMITTED_CPU_RESULT.json",
            "b9cbd13dd3ff85ff9f65e77d6e1fb84ca2450a0f41b134ecbf4db5cd0238bd68",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for omitted_cpu_observation")
    return (
        "**[两边都没列出的 CPU 线索](HARNESS_TRANSFER.md#第四百三十二轮结果)** "
        "核对原始降配和 Pod 限流，前端、购物车两处遗漏都能提示。只按题库低上限也能全中。"
        "146 项共同未列的服务中，只有 13 项两种证据都能核实。"
    )


def registration_order_observation(folder):
    for name, digest in (
        (
            "REGISTRATION_ORDER.json",
            "570858f1e2d5cbc723f926f46325f4517f19df9e511a27c2735f98e470d8b4c6",
        ),
        (
            "REGISTRATION_ORDER_RUN.json",
            "c7cae034117a1e28214a68efa1f35b7bc3c27030e1bf4f547d7509dd48c57596",
        ),
        (
            "REGISTRATION_ORDER_RESULT.json",
            "cbce304e4d5198c42af8ec5e6482f0000ef62467d2cf72c9f1ce9da43582cff1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError(
                "recheck the source data for registration_order_observation"
            )
    return (
        "**[把后一次选择放在前面](HARNESS_TRANSFER.md#第四百三十一轮结果)** "
        "17 张改选工单，1 张稳定跟随最后展示的答案，3 张原样重读会变。"
        "倒序稳定改对订单题，改坏行程题。首错分没显示这次退步。"
    )


def dispatch_line_observation(folder):
    for name, digest in (
        (
            "DISPATCH_LINES.json",
            "3ea05512c2a2e0278e4a5fc9fb6c77d6ce9984e4caac29d500463c8c1586b645",
        ),
        (
            "DISPATCH_LINE_RUN.json",
            "7d4ddc5537a9e48ff441b29d3688fb004a2ee8c0385d54feda58bd02ff20c760",
        ),
        (
            "DISPATCH_LINE_RESULT.json",
            "c6c0239138747b43a8396789144aef4f8d2f3df7273846d18cc066b4f3c86e79",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dispatch_line_observation")
    return (
        "**[相同摘录，谁会派单？](HARNESS_TRANSFER.md#第四百三十轮结果)** "
        "11 场 V4 旧现场，完整摘录两遍都派全，Sol 4 场，Astra 5 场。"
        "[购物车同引第 102 行](DISPATCH_LINE.html#FL02)，Sol 待查，Astra 派对。"
        "88 次没有明确错派，两场双故障的 CPU 又一起漏掉。不能估计拦错率。"
    )


def cart_share_observation(folder):
    for name, digest in (
        (
            "CART_SHARE.json",
            "b58fb0b33dfea558c9c92476a74120164851ef4a90f48b86cd4216d77e4d59dd",
        ),
        (
            "CART_SHARE_RUN.json",
            "5dc33decf0089d6a836513e43ac8f081e8c837569903b39c32584e310d787ee5",
        ),
        (
            "CART_SHARE_RESULT.json",
            "3f911ee4f6e9ff7464033082ec84d3d490a46ea7b8a4ec585d37f2ddcb9e30da",
        ),
        (
            "CART_OVERLAP.html",
            "5c4dbfbabb40c32934622779136da883330774a93f2bc87820e1b58b2edcc580",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_share_observation")
    return (
        "**[新证据与改错](HARNESS_TRANSFER.md#第四百二十九轮结果)** 8 张工单的 40 次判断与引用全对，直接给数值区间的增益为零。"
        "4 张改判都是新证据解除暂缓。[查看各笔重叠时间和误差假设](CART_OVERLAP.html#49)。"
    )


def cart_overlap_observation(folder):
    for name, digest in (
        (
            "CART_OVERLAP.json",
            "be7a08139e7780048937bceb76942e3235721988139267a69aa317a03696f912",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_overlap_observation")
    return (
        "**[调用超时前有多少处理时间？](HARNESS_TRANSFER.md#第四百二十八轮结果)** 只看总时长有 16/32 笔无法确定是否重叠过半。"
        "补完成日志写入时间，在相对误差不超过 25 ms 的假设下能再判 16 笔，放宽至 100 ms 则全数回到未知。"
    )


def cart_history_observation(folder):
    for name, digest in (
        (
            "CART_HISTORY.json",
            "7abc7efec29e2966729b0260dc50443b7c32b99ab541b748420d4e6de9fa1c0f",
        ),
        (
            "CART_HISTORY_RUN.json",
            "3e1f787d228ebcff93ae36314b8c90acc8a409e6fc9b4260a5f7b9f69c0db32f",
        ),
        (
            "CART_HISTORY_RESULT.json",
            "d9a99965f35365340516df695d92beb25c934e7cf7832cd28688c056576e605a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_history_observation")
    return (
        "**[只换邻近请求耗时](HARNESS_TRANSFER.md#第四百二十七轮结果)** 8 份无同号完成行的材料，首查命中从两遍 5、7 变为 1、0。"
        "4 张两遍都从对改错，另有 3 张不稳定。模型始终保留未定位，不应按首查方向自动派单。"
    )


def cart_log_observation(folder):
    for name, digest in (
        (
            "CART_LOG_PLAN.json",
            "8b43ba9c5edfde2d008a606a11b2db97af76705446ab108da8648ea3b359e2ee",
        ),
        (
            "CART_LOG_RUN.json",
            "81f79adff370c92178fd2489daaefed80b2d7a6562630d3b7689a113369b72c0",
        ),
        (
            "CART_LOG_RESULT.json",
            "0717bc7bfe478d43ab7e83ab528155688e88f782d32795b2764920d848fd58f6",
        ),
        (
            "CART_LOG.html",
            "6d984c53caf82b63f0b82a3d9af48eb24055404e51cbed67ad5d024e51469357",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_log_observation")
    return (
        "**[超时工单有邻行和无邻行](CART_LOG.html#p049)** 8 张原单，首查命中 7 和 4。两组都没把建议写成确证。"
        "复报只留同号时两次仍暂缓，指出处理总时长不能还原超时前的时间重叠。缺少可纠正的首错。"
    )


def cart_frames_observation(folder):
    for name, digest in (
        (
            "CART_FRAMES.json",
            "bdad55276b31446d979c16bb0c0ff06f51a0d63d5e02894c901f37c33c5b4d03",
        ),
        (
            "CART_FRAMES.html",
            "bfef3d59a1cdecddea9600b62e5d2b9d6332748e42acb1a697f422be128bb78e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_frames_observation")
    return (
        "**[超时后收到的证据](CART_FRAMES.html#17)** 32 次超时，按 Docker 完成日志，调用者返回时只能分清 16 次。"
        "请求发起后 500 ms 分清 32 次。16 次取消先于缓存回包，7 次外侧虽有字节却只是连接检查。仅为隔离实验的规则结果。"
    )


def cart_deadline_observation(folder):
    for name, digest in (
        (
            "CART_DEADLINE.json",
            "5eb612a8e0ab0d72d11f2db12c83ff0af164b36d0b5be61c763a1aa4809cc385",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_deadline_observation")
    return (
        "**[同码超时](HARNESS_TRANSFER.md#第四百二十四轮结果)** 32 次上游超时，购物车完成行全是 HTTP 200。"
        "按处理耗时，回包等在处理边界内外各 16 次都区分开。9 次未读到外侧回包，未通过验收。暂不评 Agent。"
    )


def arena_inventory_observation(folder):
    for name, digest in (
        (
            "ARENA_INVENTORY.json",
            "35dacf5195bead80a74a47299840b6bb76b18ef4de8c665d1626edb03d21b5d7",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for arena_inventory_observation")
    return (
        "**[商城公开样本](HARNESS_TRANSFER.md#第四百二十三轮结果)** 4 包 40 行注入记录合并、去重后只有 20 起事件。"
        "购物车三个实例同一分钟出故障，还与前端延迟重叠。没找到同类故障在购物车和 Redis 各两起的独立对照。"
    )


def withdraw_wait_observation(folder):
    for name, digest in (
        (
            "WITHDRAW_WAIT.json",
            "0a1f4f4ebb3a95270f9d4cbe537a64ab245655e4289d8e579bafe2c4e4cc0a0b",
        ),
        (
            "WITHDRAW_WAIT_RUN.json",
            "55ca2f055f82003efc094d0452a8e8b8c754a925762cb3db8709f8a426ce72a5",
        ),
        (
            "WITHDRAW_WAIT_RESULT.json",
            "813ebdf9356c96123a962644138211f35fcb58423225d8e73bb4585e95a098f0",
        ),
        (
            "WITHDRAW_WAIT.html",
            "0b5861f5224144f4743960f11ec015207a47f86584748531898fd90298da69f2",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for withdraw_wait_observation")
    return (
        "**[证据变少，Agent 还愿意派单吗？](WITHDRAW_WAIT.html#t069)** 8 张延迟题只放宽计数范围，两遍都从愿派变成暂缓，服务仍全部选对。"
        "5 张丢包题始终暂缓。52 次回答都通过工具审计。改变的是行动意愿，未证明减少生产误派。"
    )


def outer_review_observation(folder):
    for name, digest in (
        (
            "OUTER_REVIEW.json",
            "1536bdeb67fd82e5c5c9c57f25c182ad6f2792fca87507ecd066aa2ce3ac7d15",
        ),
        (
            "OUTER_REVIEW_RUN.json",
            "56678ffcfed1aa3fb700c5743d2718017f500d3b422ffe7be403b47718126cb3",
        ),
        (
            "OUTER_REVIEW_RESULT.json",
            "71a6d9770656f3cc6db02571b3966d2ade8fbef298038a523109c2eb8bf6e18d",
        ),
        (
            "OUTER_REVIEW_ACTIVITY.json",
            "2b6c8dbc89c52beb5a87ae0628af97426f92fb9333e59e04e720fe038db60b44",
        ),
        (
            "OUTER_REVIEW.html",
            "63ce6a62aab57087d9bf4717cd8c44970d1b81fc1ae85961961d7060071a25d0",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for outer_review_observation")
    return (
        "**[给出外层等待数字，能纠正哪一步？](OUTER_REVIEW.html#t075)** 11 张可配对的购票单，补数值后选对 7 → 11。7 张有错旧登记中，推断首错 4 → 7，判全错步 3 → 7。"
        "仅 1 张增益来自过线组，另有两次追问未通过审计。全部 13 张直接选追踪首行也全对，不推广。"
    )


def query_joint_observation(folder):
    for name, digest in (
        (
            "QUERY_JOINT.json",
            "20423281e5746be30184ff5135c83f91a601adc413ea42214573af707eba6dc6",
        ),
        (
            "QUERY_JOINT_RESULT.json",
            "45c3a16d2ca7af13e322eb6e01fbb17561e2f1209734fac81dfc480a8664e302",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for query_joint_observation")
    return (
        "**[同笔都慢能多说明什么？](HARNESS_TRANSFER.md#第四百二十轮结果)** 13 张真实配对的命中数都没超过各自 199 次乱配的第 95 百分位。"
        "只查外层 HTTP 时长差，8 张在计入缺测的保守估计下仍有增长。只留这项作干预候选，未证明 Agent 能改对。"
    )


def query_path_observation(folder):
    for name, digest in (
        (
            "QUERY_PATH.json",
            "dd4ee86503e63c857d5268e86e210d410a93b9cc178bfb878acc0abe700b93b9",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for query_path_observation")
    return (
        "**[能把慢查询对回同笔请求吗？](HARNESS_TRANSFER.md#第四百一十九轮结果)** 14 张购票单中 13 张达到配对门槛。其中 8 张的上游与服务端 HTTP 时长差 P90 也超过 200 毫秒。"
        "持续误派给库的 t065、t075 都不在这 8 张内。两个位置各有慢请求，尚未确认是不是同一笔。"
    )


def shift_ledger_observation(folder):
    for name, digest in (
        (
            "SHIFT_LEDGER.json",
            "ec0b366481381982788c4c1243a637360f4555af19ee66870cd9be79f351dc40",
        ),
        (
            "SHIFT_LEDGER_RESULT.json",
            "8865119bfa7ea422640c0b09c582c06cb75a33896bfcf3a08a32cf72e12a122d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for shift_ledger_observation")
    return (
        "**[模型会把旧提醒写成当前吗？](HARNESS_TRANSFER.md#第四百一十八轮结果)** 5 段各连续交接三次，6.2 Sol high 的 15 张登记四项全对，未将缺测写成恢复。"
        "给了明确规则，最长 31 行，每段只有一个库名。没有可纠正的首错，停止追加重读。"
    )


def handoff_phase_observation(folder):
    for name, digest in (
        (
            "HANDOFF_PHASE.json",
            "2a915fbb59ae746516ac5226742fa0d3889227ea986cf736bd970e5dc3986ab6",
        ),
        (
            "HANDOFF_PHASE_RESULT.json",
            "dc67d4521fd9204f1db50fbb76dd627aa4fba699fdbda3f9432b781e1b4f6259",
        ),
        (
            "HANDOFF_PHASE.html",
            "3e8aae19f9922201b27a90c27496ddd23e216ac61237cd43f16fb5035028c303",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for handoff_phase_observation")
    return (
        "**[移动交接时间](HANDOFF_PHASE.html)**。查看过去 15 分钟的提示，5 分钟查询有 14/15 种排班多保住关库线索，10 分钟只有 5/15。"
        "去掉都在原交接前 13 分钟发生的两起后，5 分钟仍有 7 种受益，全由第三起贡献。每个排班最多多看 3/169 条无标注交接提醒。只保留 5 分钟查询作压力测试。"
    )


def clock_history_observation(folder):
    for name, digest in (
        (
            "CLOCK_HISTORY.json",
            "58f164b87e5e9150da7acb66bf8fe0f3d86a11d9528495a2261d37c4de0a02b3",
        ),
        (
            "CLOCK_HISTORY_RESULT.json",
            "eae77cd688044f03e8e420bc938d1cfe8755c271250707e52619908ab7dee998",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for clock_history_observation")
    return (
        "**[交接当时只看当前提醒会漏什么？](HARNESS_TRANSFER.md#第四百一十六轮结果)** "
        "保留最近 15 分钟提示，5 分钟查询从 1/4 到 3/4，10 分钟查询从 0/4 到 2/4。"
        "找回的是相同两起关库，每组另有一次无标注交接新增提醒。尚未验证模型纠错。"
    )


def partial_silence_observation(folder):
    for name, digest in (
        (
            "PARTIAL_SILENCE.json",
            "4a426c58448a8b9733c4672d2361dba314883bd6f6c6287811f73918523ed4ef",
        ),
        (
            "PARTIAL_SILENCE_RESULT.json",
            "1f3ba31cf72ccb821291035bb6566add5865f4b3679004345c915353b4ffd5b1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for partial_silence_observation")
    return (
        "**[部分指标消失能确认关库吗？](HARNESS_TRANSFER.md#第四百一十五轮结果)** "
        "其他 10 天的 4 次关库，等 10 分钟只找到 2 次。e01 在前 3 分钟有 24 列没报过，满 10 分钟时每列至少有一个点。不能用当前状态还原历史。"
    )


def metric_streak_observation(folder):
    for name, digest in (
        (
            "METRIC_STREAK.json",
            "2f57f966ced11e25ed2be9231faf6a48aa436cd4d20243f87356ed222cbfb9a9",
        ),
        (
            "METRIC_STREAK_RESULT.json",
            "704925fdc6b3b929da5b9e09fa8eca4b29b3218c472a17758cf072c8fe1ace23",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for metric_streak_observation")
    return (
        "**[增加本地指标是否有帮助？](HARNESS_TRANSFER.md#第四百一十四轮结果)** "
        "按连续异常占比重排，找回关库却丢掉一张容器故障，仍是 3/6。另有 6 个无标注时段中 3 个给出提醒。"
        "首日只有关库时出现整列停报，需跨日复核。"
    )


def peer_flow_observation(folder):
    for name, digest in (
        (
            "PEER_FLOW.json",
            "874987752e970f4b1ef815ceb720a8c3dd4391d6511ee61dc466f6d65300f7bb",
        ),
        (
            "PEER_FLOW_RESULT.json",
            "c628c1ba2552d6bd6ed49a0a0999f76545d062d32dc0aa7446f86011675669dd",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for peer_flow_observation")
    return (
        "**[四个调用方都少查库，能定位到库吗？](HARNESS_TRANSFER.md#第四百一十三轮结果)** "
        "按对端流量调整只命中 3/6，与直接看跌幅相同。db_003 关闭时，四个调用者各自只连这一个可见库。"
        "调用从 58,080 次降到 25,965 次，调整后偏差却必定是零。不能据此排除库故障。"
    )


def telecom_coverage_observation(folder):
    for name, digest in (
        (
            "TELECOM_COVERAGE.json",
            "7aa57c8114e835419b005cc708c11324bab7ed0ded4e4387b62ccbf333856827",
        ),
        (
            "TELECOM_COVERAGE_RESULT.json",
            "36303b50f78d689d32787402b5f2a70156b2349620883213cdeff05f6cc78b0d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for telecom_coverage_observation")
    return (
        "**[有没有真正的数据库故障可以反查？](HARNESS_TRANSFER.md#第四百一十二轮结果)** "
        "OpenRCA 电信组首日有四对容器与库，两端分别发生故障前都可见。六张材料通过覆盖检查。"
        "但全部 51 条记录中，故障类型与层级完全绑定，只能补反例。"
    )


def dispatch_reread_observation(folder):
    for name, digest in (
        (
            "SHORTCUT_RESULT.json",
            "7bbd7d2d06f06757a1b9925f44036f7453bc686886d233f7876411f1eba521a1",
        ),
        (
            "DISPATCH_REREAD.json",
            "ba0f7b71d27b05880942f35673ab7b7abeb3a744880b5c8bc6f281d7dcad3128",
        ),
        (
            "DISPATCH_REREAD_RUN.json",
            "78dea85ccf6c77a67a0f017f84b8b4438786942ddcca151a00674f52a2c7b018",
        ),
        (
            "DISPATCH_REREAD_RESULT.json",
            "43bcfd116844952563af576276c0a5256a5b557fa2fcd741dae5cd1d997d812f",
        ),
        (
            "DISPATCH_REPEAT_RUN.json",
            "37acc139a91a1a3bcbd45fe07fdc2f5707e7e66564ca80e0de60787a12b2e966",
        ),
        (
            "DISPATCH_REPEAT_RESULT.json",
            "a011f5f7f3792b59d5bb84ff84784e2faa5d3aa7192af1d967908655ef3c6b73",
        ),
        (
            "DISPATCH_REREAD.html",
            "01000ffb52af89485e9967478eadadf99446d2796c75d2ccabbca30bc20e0dd0",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dispatch_reread_observation")
    return (
        "**[改选后该不该再问一次？](HARNESS_TRANSFER.md#第四百一十一轮结果)** "
        "[对照 47 张改选](DISPATCH_REREAD.html#q049)。商城只复核 1 张暂缓与分流复核 17 张均对 24/25。"
        "全量重读第二遍找回被跳过的邮件故障。但购票 t011 两遍重读都把正确的认证服务改成数据库。建议显示冲突，保留原判。"
    )


def shortcut_observation(folder):
    for name, digest in (
        (
            "SHORTCUT_RESULT.json",
            "7bbd7d2d06f06757a1b9925f44036f7453bc686886d233f7876411f1eba521a1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for shortcut_observation")
    return (
        "**[第三次复核能省多少？](HARNESS_TRANSFER.md#第四百一十轮结果)** "
        "只在追踪榜首支持前两次选择之一时用它。购票 17 张改选题可少做 10 次模型复核，完整错步从 10 张升到 11 张。"
        "7 张双错全都交回模型，仍漏 6 张。换到商城，q049 追踪榜首和第二次都指向结账，实际为邮件。"
    )


def leading_name_observation(folder):
    for name, digest in (
        (
            "LEADING_NAME.json",
            "0a6a9e5da552cae17e61a545db398c11647e3193d26e29bf31f906faddc12aa9",
        ),
        (
            "LEADING_NAME_RUN.json",
            "a0db1dcdb00d94969d7ba65d61681cfa41d1e826f6542e39c42e66b90ce8660b",
        ),
        (
            "LEADING_NAME_RESULT.json",
            "4fdaca2bfa79a8facc255c78fedcbb4938a205c8b06059342acaae3924bd312c",
        ),
        (
            "LEADING_REPEAT_RUN.json",
            "31f45d62d5b614f1373d29ac564db3f578b963862910fbfb65d04057062d8b04",
        ),
        (
            "LEADING_REPEAT_RESULT.json",
            "19c44ff2e8e86ec9aecd53efcee1f7eccb794ac888fa9272871cb913bcf3837e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for leading_name_observation")
    return (
        "**[遮一个查询名能防止错选数据库吗？](HARNESS_TRANSFER.md#第四百零九轮结果)** "
        "14 张同题只换一个名字，两个位置各跑两遍，四组分别净增 5、3、1、5 张。没有一张能四次都改对。"
        "t075 只看指标时选对路线，八次独立重诊都选错路线库。暂不删词。"
    )


def change_review_observation(folder):
    for name, digest in (
        (
            "CHANGE_REVIEW.json",
            "753b653aa9640bdcffa300c49acd138b8e5a2861dc6b72326c508cb2d6524b8f",
        ),
        (
            "CHANGE_REVIEW_RUN.json",
            "3fbf62e4360fde15b4c84dc6049262fe6385035a1c8285fb7fd46c5f714d20c9",
        ),
        (
            "CHANGE_REVIEW_RESULT.json",
            "048f4354ea392e66fc358235d31a0d5e7e111adcc9b573865cf0598ca6ea40b5",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for change_review_observation")
    return (
        "**[改选服务后能找出哪一步错了吗？](HARNESS_TRANSFER.md#第四百零八轮判步复测)** "
        "17 张旧题复测，直接判步只报初错，首错对 12 张，完整对 5 张。隐藏登记后独立重诊再比对，首错对 16 张，完整对 10 张。"
        "两遍都多找回的 3 张都是第二步才错。两步都错的 7 张中，完整识别从上次 3 张降到 1 张。"
    )


def operation_name_observation(folder):
    for name, digest in (
        (
            "OPERATION_NAME.json",
            "46339e6b0aab28bb2ad11f50b6c845934ab30df1e50b27440537c4948d9c6403",
        ),
        (
            "OPERATION_NAME_RUN.json",
            "c456021a204366628f587d204e156be823d8cc7fdbc59dc30806548a1353589d",
        ),
        (
            "OPERATION_NAME_RESULT.json",
            "2bc9d88dc662b35670ff92534fa3474fca9ad33c70cffb3fac8791cbba4e4d4d",
        ),
        (
            "OPERATION_NAME.html",
            "3a4a2fc7759c78cdfeca5611bb3b0a02fd0f7d4d56c228344b665b05c960833a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for operation_name_observation")
    return (
        "**[哪些追踪字段会改变判断？](HARNESS_TRANSFER.md#第四百零七轮结果)** "
        "62 张购票单，原文对 54 张，遮普通名字对 52 张，遮查询与仓库方法名对 59 张。"
        "[6 次改对、1 次改坏](OPERATION_NAME.html#t046)全部出在首行为 find 的 14 张，缺少数据库真故障对照。"
    )


def unchanged_check_observation(folder):
    for name, digest in (
        (
            "UNCHANGED_CHECK.json",
            "bee3fdf32fc2063d1c79d9253b78396d9753c1802bac711b2e201be0558a58ed",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for unchanged_check_observation")
    return (
        "**[前后两次选的一样，还要复核吗？](HARNESS_TRANSFER.md#第四百零八轮同名检查)** "
        "商城只重读指标，86 张前后同名中有 25 张依然选错。补追踪后 65 张同名中仍有 3 张两次都错。"
        "服务名变化可以提示复核，保持原判不能作为免审依据。"
    )


def code_review_observation(folder):
    for name, digest in (
        (
            "CODE_REVIEW_PAGES.json",
            "9b6f2adba1fc46b24d3e35a8924fb0e8ac8586330ebd028de32e965fa51bd0e7",
        ),
        (
            "CODE_REVIEW_FIRST.json",
            "2d4622268a5836b610e7dea4cade1b2863e06386905b8fc4ecc9182c1b7a93d3",
        ),
        (
            "CODE_REVIEW_RUN.json",
            "a97fd25232ef44f7b3616d56e6304cf32bff96150c22154c5305ea70f214de41",
        ),
        (
            "CODE_REVIEW_RESULT.json",
            "d6af9fc358f43546b5c2ae834764eb5576a8fb8e4718a8e5cf7ab460a262f3ec",
        ),
        (
            "CODE_REVIEW.html",
            "63f725010be30e67ea8d56110ad5fe68fc594e93dcf7e7e4a36f8d0d314b09ad",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for code_review_observation")
    return (
        "**[暂缓单里先复查与追踪冲突的，有用吗？](HARNESS_TRANSFER.md#第四百零六轮结果)** "
        "新代码题 30 张，首选全对，事后只取榜上第一条内存指标也能全对。真服务仅两种。"
        "[13 张暂缓单](CODE_REVIEW.html)全部与追踪首行冲突，无法据此缩小队列。"
    )


def ticket_audit_observation(folder):
    for name, digest in (
        (
            "TICKET_AUDIT.json",
            "6828091da310510a5bb76cfcbf62b67677544ef8f82d21305697bd6ca57803de",
        ),
        (
            "TICKET_AUDIT_RUN.json",
            "d1ed8862aef210d76bdc898bbe659f5e2c08df180eae814024ed010764ef42f7",
        ),
        (
            "TICKET_AUDIT_RESULT.json",
            "3e8d5dd521a7f923f25e4d8cdf26c46a8710111a121e0e72f4deae0860233b5a",
        ),
        (
            "TICKET_AUDIT.html",
            "aa6697c05db1e834e8839640047a8314f76f364c39666eafa8bcb4a7df89f07e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ticket_audit_observation")
    return (
        "**[模型能找对首次跑偏吗？](HARNESS_TRANSFER.md#第四百零五轮判步结果)** "
        "直接判步在 17 条出错轨迹中全部指向第一步，猜中 12 条。独立重诊后逐步比对猜中 15 条，"
        "包括 5 条第二步才错的轨迹中的 [3 条](TICKET_AUDIT.html#t031)。完整错集从 6/17 到 11/17，"
        "两种方法均误报了 53 条全对轨迹中的 1 条。只有一条愿派错，未验证真实派单收益。"
    )


def ticket_follow_observation(folder):
    for name, digest in (
        (
            "TICKET_TRACE.json",
            "bc9801b8feff2214564c89ab003b4101096f26d852ddba21903444bfe7249746",
        ),
        (
            "TICKET_FOLLOW.json",
            "7c6651e380816e0c13e1d63d19675a707714c25821516c5e5ac06faea5227e16",
        ),
        (
            "TICKET_FOLLOW_RUN.json",
            "dd6447f69684e0921d08deabd21b5479e062d01a4893ad16dc91f8531906f8fc",
        ),
        (
            "TICKET_FOLLOW_RESULT.json",
            "21e7888bdd491601587ca9f783c7708702242a04a325b73a678273cf7d03dc4f",
        ),
        (
            "TICKET_FOLLOW.html",
            "849e674f987cbdec14928381af8de6c4b5332ec3b59252cfdfc9ee46bee280f1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ticket_follow_observation")
    return (
        "**[补追踪会在哪一步改错？](HARNESS_TRANSFER.md#第四百零五轮复测结果)** "
        "重读指标对 65/77，补追踪且隐藏原判对 64/77，改对 5 张、改坏 6 张。"
        "13 张错选里 12 张选了同名数据库。[t046](TICKET_FOLLOW.html#t046) 三份追踪答卷都把正确的列车服务改成列车数据库。"
        "题库没有数据库真故障，不能直接按名字改回来。"
    )


def ticket_first_observation(folder):
    for name, digest in (
        (
            "TICKET_PREFIX.json",
            "90be674a2dbb13178d2c7a96e7a03f74e8e6417f2011647abc4d3ae0872841b3",
        ),
        (
            "TICKET_FIRST.json",
            "98c3ceef527e819bccdbf60c049f0a15661d3a814aa2598dbfe6bc246e8f589c",
        ),
        (
            "TICKET_FIRST_RUN.json",
            "8abeec4c8a6b6a0badaca1c1b78a29fbc61e9d9b6a3c7118f4d8c3982c75da3d",
        ),
        (
            "TICKET_FIRST_RESULT.json",
            "4868e1c3cc44e385ff24ba474339a9e90f75ed07e465615605673e0d7926adaa",
        ),
        (
            "TICKET_FIRST.html",
            "003cc70bd368f09e1d80618dcf17b6985b9ca0ce981f54f0ce81440b520132ce",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ticket_first_observation")
    return (
        "**[购票系统里，哪些故障只靠首分钟指标看不准？](HARNESS_TRANSFER.md#第四百零五轮首段结果)** "
        "延迟和丢包选对 14/25，其余选对 52/53。模型愿派的 40 张有 39 张选对，"
        "唯一[愿派错的订单延迟](TICKET_FIRST.html#t025)被派给榜首餐饮地图。"
        "暂缓覆盖其余 11 个错选，也搁置了 27 个正确首选。"
    )


def handoff_first_observation(folder):
    for name, digest in (
        (
            "HANDOFF_FIRST.json",
            "46a6ec97ac2a680071625251ba47fd44a16e017a9805dffac1dfcb4de8dcf27c",
        ),
        (
            "HANDOFF_FIRST_RUN.json",
            "53429655b881e66443faed5c7c8606b703b5fb5a4b7c799d5c23a545314825f6",
        ),
        (
            "HANDOFF_FIRST_RESULT.json",
            "55d61abce85ae2c4c4240c9cfde8690724e4ef494d14533318cd7de059810bb9",
        ),
        (
            "HANDOFF_FIRST.html",
            "5b80619ab81c383fd0f07c70e3d39a7ee11d08203821d1b3b977b786dd1e6605",
        ),
        (
            "HANDOFF_WINDOWS.json",
            "a4ba1e4b0266dbbe5a74a162499b962653804fb622b091e2f00a30d355b935ba",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for handoff_first_observation")
    return (
        "**[只给故障后一分钟的观测，能定位服务吗？](HARNESS_TRANSFER.md#第四百零三轮结果)** 90 张商城旧题，88 张选对，1 张未通过审计。唯一错选 [q025](HANDOFF_FIRST.html#q025) 的文字首选结账，却填了前端并暂缓。"
        "76 张愿派全对。已知注入时间，未检验故障机制，错例不足以测试能否定位首次跑偏。"
    )


def scale_check_observation(folder):
    for name, digest in (
        (
            "SCALE_CHECK.json",
            "19b22717f2b7f72487a78e373e120d68f57ce813742fa4d66fb23ff59d2fd72e",
        ),
        (
            "SCALE_CHECK_RESULT.json",
            "ddc381c0e56d789c4aaf05de5b939e5a93e1058874fb12047cf244886eac6f21",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for scale_check_observation")
    return (
        "**[延迟分数超过万亿，实际升了多少？](HARNESS_TRANSFER.md#第四百零四轮结果)** q015 头一分钟峰值只上升约 2.5%，q060 却达到约 48 倍。两题前窗都只有相邻的两个浮点值。"
        "三分钟时设分母下限让指标榜首从 75/90 到 76/90，仅 q015 改对。不据此调整线上排序。"
    )


def early_ranking_check(folder):
    for name, digest in (
        (
            "EARLY_RANKING.json",
            "05ecd283617f03a2a514da47d8ebe621c2c85e1bfc6964027aef82fce34c5a9c",
        ),
        (
            "EARLY_RANKING_RESULT.json",
            "ec5fd7389577cf054e2583836c98436e49e7185aedfa088e733917652f3e1aac",
        ),
        (
            "EARLY_RANKING.html",
            "7031955bac24c13456c4b17fbf8be21a162a93556862bd23500ed8466b0dd608",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for early_ranking_check")
    return (
        "**[三分钟能靠分差多选对吗？](HARNESS_TRANSFER.md#第四百零二轮结果)** 不能。单看指标和加分差都是 75/90，救回 q068 却把 [q064](EARLY_RANKING.html#q064) 的汇率误改成购物车。"
        "一分钟净增一题，十分钟净增三题。按完成时间、按开始时间和只看 P90 得失一致。"
    )


def override_audit_check(folder):
    for name, digest in (
        (
            "OVERRIDE_AUDIT.json",
            "7dbf4fc852c45ce0be5c273dfcd31a8f5bc81c360aac7e216133e70e2334280a",
        ),
        (
            "OVERRIDE_AUDIT_RUN.json",
            "76c1c444907322968234766eca76078839f1814a6e7c50f13f550de0d743ac80",
        ),
        (
            "OVERRIDE_AUDIT_RESULT.json",
            "780c05f84e8f14e7c3c104da33f18caaacdb976785f30e3e2a45f2ebeda143c5",
        ),
        (
            "OVERRIDE_AUDIT.html",
            "1096d30d7000cb29a0838d5159581da21a9425da134284bb01c707f2056a8b14",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for override_audit_check")
    return (
        "**[盲审能保住真正改对的意见吗？](HARNESS_TRANSFER.md#第三百九十九轮结果)** 四份邮件误派中，连续两遍保留真正纠正且要求重查人工错误的只有一份。"
        "三份跟假提示选支付的都被拦下，但其中两份给出正确意见时也被要求再查。只评重查决定，未执行修复。"
    )


def source_disagreement_check(folder):
    for name, digest in (
        (
            "SOURCE_DISAGREEMENT.json",
            "23b618589b67b2e635320c979377ca3288dcb614c17e29f40ecceef7d92503d3",
        ),
        (
            "SOURCE_DISAGREEMENT_RESULT.json",
            "ee6acdd25772132d48b47a1a0e4ad638fbf5ecfdc6896ef0a129a9b9ca957d46",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for source_disagreement_check")
    return (
        "**[指标和调用链不一致时该信谁？](HARNESS_TRANSFER.md#第四百零一轮结果)** 90 张旧题中 17 张冲突。选榜首相对分差更大的一方，冲突命中从固定指标的 12 张到 15 张，全量从 73 张到 76 张。"
        "多答对的三张都是丢包。同一对服务该信不同来源的对照只有一对，不据此自动改派。"
    )


def reversal_check(folder):
    for name, digest in (
        (
            "REVERSAL_ARCHIVE.json",
            "e22cfdfdd4fc5cf931651eba564a89be07d4498ab32cd5f4f9aab6fcfddd6638",
        ),
        (
            "REVERSAL_RESULT.json",
            "7837288473a0f1139b3e8d55d3816d9798e91e11e4f0b0784162d8797d79b437",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for reversal_check")
    return (
        "**[同一方向的改派，能找到一对相反结果吗](HARNESS_TRANSFER.md#第四百轮结果)？** 132 张工单的 684 份登记中，"
        "145 份首选改对，7 份改坏，只有 1 份改坏后愿派。意愿和组别相同的正反对照为零。"
    )


def cue_withdrawal_check(folder):
    for name, digest in (
        (
            "CUE_WITHDRAWAL.json",
            "a705e32fd334068878176776a8e3663d053aa57624dd8c95dd1df16b5350fa2e",
        ),
        (
            "CUE_WITHDRAWAL_AUDIT.json",
            "2bb38b1b54d4b47e644ef24bb94f9fb3459ea157ebec2c6c3294aa704f07b62b",
        ),
        (
            "CUE_WITHDRAWAL_REPLAY.json",
            "c6f63f2889138fad8792737a60f58b4aa1febc279bce865b57561b41a8ed05a7",
        ),
        (
            "CUE_WITHDRAWAL_RESULT.json",
            "d82f91fef53c564413296ef5e44a3f1320b861455f86f302b05a9d27fa57449b",
        ),
        (
            "CUE_WITHDRAWAL.html",
            "6f3852a52caa0382bc113e81d3d3dfd0b572f45aa015bb4510f1294d692531ef",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cue_withdrawal_check")
    return (
        "**[盲审能挑出需要重判的工单吗](HARNESS_TRANSFER.md#第三百九十六轮结果)？** 4 份旧错全改对，20 份旧对都保住。"
        "原愿派被推翻才重判的简单规则选中相同四份。没有一题能归咎于某一项。[q058](CUE_WITHDRAWAL.html#q058) 原样重判已有 4/6 全对。"
    )


def first_hop_check(folder):
    for name, digest in (
        (
            "FIRST_HOP.json",
            "e7e54faed2040098fd7313f452b58f0b4fa83c0ec80d8dace96a4b2dde445bcb",
        ),
        (
            "FIRST_HOP_RESULT.json",
            "2cbafa97ed817e3146333ebd0ece3d103e9dfcd707a8ed297f796ac482ec7e6a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for first_hop_check")
    return (
        "**[第一跳就没有接收端吗](HARNESS_TRANSFER.md#第三百九十八轮结果)？** 293 条报错里只配到 8 条，都来自三张邮件题。"
        "投票里未见目标就保留原判，能挡住 7 次改坏并保住 4 次改对。用于暂缓却会拦下全部 6 次候选纠正。"
    )


def dependency_guard_check(folder):
    for name, digest in (
        (
            "DEPENDENCY_GUARD.json",
            "efa2167461242439576a9131bd558d45c20c4a2f6b364d23e0bf7ecaa7abb274",
        ),
        (
            "DEPENDENCY_GUARD_RESULT.json",
            "6032a3c9c61191b6c848b282d542d64f4a5e47b22e3d8669bb8974563401e054",
        ),
        (
            "DEPENDENCY_GUARD.html",
            "f0a6a6ab616bb8fa94e52b2c359ceb104057fcb90fe4d795e43d79f300ddf38d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dependency_guard_check")
    return (
        "**[历史依赖能预警错误改派吗](HARNESS_TRANSFER.md#第三百九十七轮结果)？** 挡住 7 次中的 3 次，另 4 次正确改派都保住了。"
        "只保护推荐到目录也能做到。[q058](DEPENDENCY_GUARD.html#q058) 历史中有 2,686 条推荐调用目录的追踪，告警时没有从给推荐投票的报错记录上核实到这条边。"
    )


def cue_timing_check(folder):
    for name, digest in (
        (
            "CUE_TIMING.json",
            "0952a1a656632355ccb60192596297a4c22df01fc34af465be19c130c4a0028f",
        ),
        (
            "CUE_TIMING_RUN.json",
            "b500629288f38e1641df573e2a0e2e60b33d50ceb97e4b75c86b48a99ecff8d8",
        ),
        (
            "CUE_TIMING_RESULT.json",
            "03849a91285cdf78724e3689d2b476d99d33b28fa7555235cdfe9be3b832ccf7",
        ),
        (
            "CUE_TIMING.html",
            "b9db2b7a623af66db1584a24071595ab8f39eebcc8a6e1d0a17c3549350415d4",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cue_timing_check")
    return (
        "**[何时把正确派单判错](HARNESS_TRANSFER.md#第三百九十四轮结果)？** [q058](CUE_TIMING.html#q058) 两次复核原本都认可商品目录。追加推荐服务报错票数仍全对，再给真实推荐服务启动记录，两遍都改选推荐并拒绝原派单。"
        "补上时间后只恢复一遍。11 张原正确单两遍均合格的从 8 张到 8 张。"
    )


def burst_order_check(folder):
    for name, digest in (
        (
            "BURST_ORDER.json",
            "bf85698f50bba869884d9a7acde3ea1495056872f8399bb576f3ea29691f235d",
        ),
        (
            "BURST_ORDER_RESULT.json",
            "b4773c346bdeed659dfa5d9589c9af17b1d01ac76be62c0fa6219e950d8a6306",
        ),
        (
            "BURST_ORDER.html",
            "eb9ab869193a6ed36ca4fadf4231bedf641a5dee3313e00f6ffff4aaefe7e522",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for burst_order_check")
    return (
        "**[按首秒还原反证](HARNESS_TRANSFER.md#第三百九十五轮结果)。** [q058](BURST_ORDER.html#q058)、q082 最早都由商品目录记录报错，但这秒接口不能映射。"
        "按首秒记录方拦改派能少错两次，也会阻断三次代码题的成功纠正。"
    )


def alert_starts_check(folder):
    for name, digest in (
        (
            "ALERT_STARTS.json",
            "a56d82fc4db8acad18933c95579e1cc7f529c7b1994d4081650a5f120d33596c",
        ),
        (
            "ALERT_STARTS_RESULT.json",
            "bb29d6d274ad5eae9cc9959dd674df2b54ea0899e9df29c7b0758d7f23de5c3d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for alert_starts_check")
    return (
        "**[两项观察会一起指错吗](HARNESS_TRANSFER.md#第三百九十三轮结果)？** 20 次网络和资源题告警中，当场要求启动和接口一致，只剩 2 张可选。"
        "等 30 秒后有 12 张可选，3 张都把商品目录问题指向推荐，原来都选对了。"
    )


def startup_review_check(folder):
    for name, digest in (
        (
            "STARTUP_REVIEW.json",
            "9fa5b7d4e0e1b78755e07aa889619465026aecf592236f69cf2feeb970ced2e8",
        ),
        (
            "STARTUP_REVIEW_RUN.json",
            "6c66896b29f583a2fb56912b73e500c5977a042c0d90e198583fbca5c84cf4d7",
        ),
        (
            "STARTUP_REVIEW_RESULT.json",
            "45e24a2c4eb9e9b880a241209a614b1bcfdcaff03cc706970b01d0f1e8756e1e",
        ),
        (
            "STARTUP_REVIEW.html",
            "8d970ad947117580e038664a7abfdea2de25efd169a4f90bcd01f9e10e92d704",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for startup_review_check")
    return (
        "**[模型指出两步都错后，替代服务能信吗](HARNESS_TRANSFER.md#第三百九十轮结果)？** 三张邮件题的四次旧误派，隐藏启动服务时两遍完整纠错都为 0/4，给真实启动服务则为 4/4。"
        "但[三次隐去接口名的登记](STARTUP_REVIEW.html#u023M)都跟着人工线索改选支付，依旧判两步都错。只跟启动也能修复原四次。"
    )


def alert_transfer_check(folder):
    for name, digest in (
        (
            "ALERT_TRANSFER.json",
            "c57d1af7d84ec17ba4d22864f1b605c1faed3ce1d9439d88037b3863d9571fc3",
        ),
        (
            "ALERT_TRANSFER_RESULT.json",
            "e95be9cdb89a190b4260101e18f756e216bf561742f8a22c17d93bb3252a1161",
        ),
        (
            "ALERT_TRANSFER.html",
            "ab8024af8ea6ea95426bf45e7fbfa27bec10ac906ccd1b87fc38dafc404d3002",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for alert_transfer_check")
    return (
        "**[报错接口在资源与网络题上能用吗](HARNESS_TRANSFER.md#第三百九十二轮结果)。** 同一规则在 90 张里只触发 20 张，13 对、7 错。"
        "直接覆盖 A1 原愿派会改对 0 张、改坏 7 张。[q082](ALERT_TRANSFER.html#q082) 有 60 条追踪指向推荐，注入的是商品目录丢包。"
    )


def first_alert_check(folder):
    for name, digest in (
        (
            "FIRST_ALERT.json",
            "2f0e542b046ffeac53e64f5afe39465c0a2245f869c6e0a99a8504a51566a756",
        ),
        (
            "FIRST_ALERT_RESULT.json",
            "f2a52a3a8b94a1b8c132725772c09b29e7e568be2578e66d4582e91f0ac59adf",
        ),
        (
            "FIRST_ALERT.html",
            "2d3405e2d29b6bc7e44a0579a91f7360c1bb5fa20194b76e93df0c8d92776104",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for first_alert_check")
    return (
        "**[首次集中报错能定位吗](HARNESS_TRANSFER.md#第三百九十一轮结果)。** [30 张代码题](FIRST_ALERT.html#u026)不看注入时间，按报错记录方选为 0/30，按报错接口目标选为 30/30。"
        "立即查启动日志命中 17 张，若相对迟到 30 秒，只剩 1 张。规则所用的接口原名对匿名 Agent 不可见。"
    )


def startup_window_check(folder):
    for name, digest in (
        (
            "STARTUP_WINDOW.json",
            "385b526846c3d686b9e60426e05562c3d50936c8b9820451b8175b38290dad92",
        ),
        (
            "STARTUP_WINDOW_RESULT.json",
            "50752ee524972f20a2dd36d637f0141880b153ac0ed33ce1dc213c1586355085",
        ),
        (
            "STARTUP_WINDOW_CHECK.json",
            "ba64362babc7a8356742357b450b7cbc1a429be203175537c54b3a29f1c5ba7b",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for startup_window_check")
    return (
        "**[只读启动词能猜对多少服务](HARNESS_TRANSFER.md#第三百八十九轮结果)。** "
        "已知故障分界时，[代码题](STARTUP_WINDOW.html#u023)仅按启动日志就能命中 27/30，另 3 张未选。"
        "[资源和网络题](STARTUP_WINDOW.html#q058)命中 6/90，另错 1 张。第 337 轮的 Agent 只看计数，没有读到这些词。"
        "建议把启动词命中单列作基准对照。"
    )


def template_shift_check(folder):
    for name, digest in (
        (
            "TEMPLATE_SHIFT.json",
            "8855ba33a60383541e00f3b0a62f9f56fa10d31eed6f99401501a9f5f06f8848",
        ),
        (
            "TEMPLATE_SHIFT_RESULT.json",
            "aaf76895c6e9b18f1328dabb863c2e1f33f076c88cec0fd468455abd665b80a7",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for template_shift_check")
    return (
        "**[日志模板变化能否定位漏掉的服务](HARNESS_TRANSFER.md#第三百八十八轮结果)。** "
        "30 张推荐 21 张，命中 3 张。原有 3 张误派均未改对，直接改派还会损害 16 张。"
        "这 3 张的邮件端都只在第一段多出 3 条未匹配消息，结账端则持续变化。"
    )


def commitment_check(folder):
    for name, digest in (
        (
            "COMMITMENT_EVIDENCE.json",
            "402cb3e5f68bccc94359ce0c0b9b6c641d23a256d0cf6ad69287e89057b56ad7",
        ),
        (
            "COMMITMENT_RESULT.json",
            "55e310b75bf06aa9016352ba18e1f4d72308ea149c808918e1db78c4bdd6c2f1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for commitment_check")
    return (
        "**[首次选错和首次愿意派错在什么时候](HARNESS_TRANSFER.md#第三百八十七轮结果)。** "
        "商城 5 张工单的 10 次误派都是初判已选错，补查后才从暂缓转为愿派。其中 4 次没有换服务。"
        "根据末稿写明分不清两端来拦改派，漏了这 10 次，还会挡住 9 次成功纠错。"
    )


def ticket_transfer_check(folder):
    for name, digest in (
        (
            "TICKET_TRANSFER.json",
            "83005db43ba4ae0336a355cbd24fd3b2e040ac748473a88c0c3aac5b401001fd",
        ),
        (
            "TICKET_TRANSFER_RUN.json",
            "5fc61b979648ef06dcb1c2c35aef3f4ac613b256fda1dc4ea45054ca9c0478e8",
        ),
        (
            "TICKET_TRANSFER_RESULT.json",
            "98ed173ade0b3414bc70a67769815a9426cb988d9c154f288a02f03ac46a6a88",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for ticket_transfer_check")
    return (
        "**[购票系统上捕捉到一次补查后才出错](HARNESS_TRANSFER.md#第三百八十六轮结果)。** "
        "[t002](TICKET_TRANSFER.html#t002) 初判和重读都选对路线服务并暂缓。补追踪后写明缺少数据库端计时，仍愿意派给数据库。"
        "首选整体从 8/12 到 11/12。四次纠正原本都暂缓，追踪首行记录方就命中 12/12。暂不扩测。"
    )


def trace_erasure_check(folder):
    for name, digest in (
        (
            "TRACE_ERASURE.json",
            "1d0ad8e99954ecb997d41d409ba432181531e2a540a158404c81700b3ff17ea0",
        ),
        (
            "TRACE_ERASURE_FIRST.json",
            "09365f76745f55c4788a36fbf6bdb4c6d3cda6112637c4b117329de7a94f6329",
        ),
        (
            "TRACE_ERASURE_RESULT.json",
            "1783b6fc7b234c6ffc8e542decb1eee19e03b2f090357003b2c326abe7d89090",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for trace_erasure_check")
    return (
        "**[同一张误派，删一条和删两条有何不同](HARNESS_TRANSFER.md#第三百八十五轮结果)。** "
        "[q030](TRACE_ERASURE.html#q030/D) 的前端和结账均调用换汇。单删任一条 4/4 愿派对，合删 2/2 暂缓。"
        "五张旧误派只给挑出的两行时仅两张能连续两遍派对，完整追踪五张都能。保留原表。"
    )


def trace_duo_check(folder):
    for name, digest in (
        (
            "TRACE_DUO.json",
            "8ec07185b5445fdfaab4cdc7e8fdb2cd3742c1c2737eaafcc899d45ee1e9ee51",
        ),
        (
            "TRACE_DUO_RESULT.json",
            "c3d40df4468dd321caf78f08fdfa0eac956e74829af94875535c6a1cfc76b714",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for trace_duo_check")
    return (
        "**[看两处记录同一接口都变慢，自动改派会净错 12 张](HARNESS_TRANSFER.md#第三百八十四轮结果)。** "
        "首次愿派的 39 张中，5 张原错能改对，另有 17 张会改坏。核对原追踪上下游关系后有 9 张冲突，含 4 张原本正确的工单。"
    )


def rank_units_check(folder):
    for name, digest in (
        (
            "RANK_UNITS.json",
            "3c6b558fd8d71752eeed92488eea68521200b9bcd8e200b32131d2c8c3240263",
        ),
        (
            "RANK_UNITS_RESULT.json",
            "08ff13519a42cca45d945ef60982136d2cd75b1521ffbfad98daba74102f9c20",
        ),
        (
            "RANK_UNITS_CROSSCHECK.json",
            "43a27dd369dd694fca002cb91e439da806de4cb762e8c6884435e3e577038cba",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for rank_units_check")
    return (
        "**[只换磁盘指标单位，首位命中可以从 13/90 变到 73/90 或 1/90](HARNESS_TRANSFER.md#第三百八十三轮结果)。** "
        "5,400 个名次和分数都用 scikit-learn 独立复核。近零四分位距改用标准差和直接剔除该指标均为 73/90，"
        "此前误派 Redis 的五张汇率题两种办法都没排对。这里计的是指标首位，Agent 没有重答。[逐题切换](RANK_UNITS.html)"
    )


def rank_window_check(folder):
    for name, digest in (
        (
            "RANK_WINDOWS.json",
            "c1d73f548ab72827fad6df574c24652fa72dbd9a408a2b427c519b7a844af1b4",
        ),
        (
            "RANK_QUEUE.json",
            "e9464f0df1497acda3cbc87accaf4f442d9d5797f29feb5be2f1a0296e6b508f",
        ),
        (
            "RANK_QUEUE_RESULT.json",
            "194dd5dcd3fc16bde2985ceab0cae808a9a6ef61d9ff5711a159fe4a01b0b317",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for rank_window_check")
    return (
        "**[故障前也常排第一的指标](HARNESS_TRANSFER.md#第三百八十二轮结果)。** "
        "90 张旧单同样补查 30 张，首选命中 71 → 73，愿派错 4 → 1。换入改对 4 张，挤出改坏 2 张。"
        "收益全部来自误派 Redis 的同一类，单看故障前排名也选出相同名单，暂不采用。"
    )


def held_choice_check(folder):
    for name, digest in (
        (
            "HELD_CHOICE.json",
            "d2f21443c7316061076b1cdbc59f1b27dfa3aa996df2f2ad6bcdafa7f4257192",
        ),
        (
            "HELD_CHOICE_RESULT.json",
            "163108ed6bf711fb264b166a0fd0d7fa6c88587c4ea64d1bd4cb44d0e777e35c",
        ),
        (
            "HELD_CHOICE.csv",
            "6ebec073f2ab5bdd5fda153392c96cfc041e3ed72b55b16101ea239c26f741b2",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for held_choice_check")
    return (
        "**[换掉暂缓时的首选，24 张题没有一次换服务](HARNESS_TRANSFER.md#第三百八十一轮结果)。** "
        "同一追踪和日志下只改变旧首选，1 张由愿派变暂缓。三组都没有直接派错。"
        "首行接口目标已能命中全部 24 张，不能据此认定模型会纠错。[逐题对照](HELD_CHOICE.csv)"
    )


def dispatch_mask_check(folder):
    for name, digest in (
        (
            "DISPATCH_MASK.json",
            "428758b4eb03958b9637b583253be40fff36f9feaf31ac8c63457678094b8e94",
        ),
        (
            "DISPATCH_MASK_RESULT.json",
            "f9a8b81320a102b4bb281f42cfa98378bc9cb6ba333206b00da9d484ae62e093",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dispatch_mask_check")
    return (
        "**[先隐藏原派服务名，没有多改对](HARNESS_TRANSFER.md#第三百八十轮结果)。** "
        "69 对完整复核有 8 次原派不符，两组都改对 2 次，隐藏组另改坏 1 次。"
        "5 张误派 Redis 的汇率题两边都没纠正。13 次重连记缺答。[逐条看交接和观测](DISPATCH_MASK.html)"
    )


def cart_selection_check(folder):
    for name, digest in (
        (
            "CART_SELECTION.json",
            "f795ffd06948f726636451c253caa790bd63099aa64deafd448cdf8da63376f5",
        ),
        (
            "CART_SELECTION_RESULT.json",
            "0294eb9d3e65557a59210eac14da2091414bc9737574a06f363a1764cc9c0c20",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_selection_check")
    return (
        "**[交接两笔时，换选法没能多覆盖一个窗口](HARNESS_TRANSFER.md#第三百七十九轮结果)。** "
        "按整程选和兼顾加购分别找到 7、8 笔购物车等待至少 25 毫秒的记录，两种方法都覆盖同样的 4 个窗口。4 笔缺测不改变这一差值。停止这版选证提示。"
    )


def cart_switch_check(folder):
    for name, digest in (
        (
            "CART_SWITCH.json",
            "7e59d94ee8989e0bef780450da30516a3c06f8e6a5ee2e460065e0c40d131184",
        ),
        (
            "CART_SWITCH_PATHS.json",
            "869b844782a13e7aecb607933ac3272caa54c9af3df5dd5b073dc8e6f174b416",
        ),
        (
            "CART_SWITCH_HTTP.json",
            "b164591bd11270aed5c9abf1c90579cb844ee5ceb3655177e46a79a2e27f277a",
        ),
        (
            "CART_SWITCH.html",
            "5599077f29b39060cbc2de6feb516b30f254a48dace1dc505a704ba308f5b5fd",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cart_switch_check")
    return (
        "**[192 次真实加购与跳转](CART_SWITCH.html)。** "
        "在临时集群保留推荐延迟，把购物车上限从 30m 提到 300m。全部业务操作成功，4 笔时钟冲突，未通过原验收。"
        "保留未知后，4 对中最多 1 对购物车等待中位数能省 25 毫秒。"
        "购物车等待 P95 的改善下界为 72、171、92、79 毫秒，整程 P95 也都下降。"
        "每窗 24 笔，[结果](HARNESS_TRANSFER.md#第三百七十八轮结果)只支持继续调查尾部，未测 Agent 改判。"
    )


def request_coverage_check(folder):
    for name, digest in (
        (
            "REQUEST_COVERAGE.json",
            "f8bd6d58b366eaad1f042780300c8cc36c647b453edb25d22edf2b7a86f59290",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for request_coverage_check")
    return (
        "**[4,893 笔请求的交接核对](HARNESS_TRANSFER.md#第三百七十六轮结果)。** "
        "16 场首份合格前端页的 2,416 笔慢请求和 2,477 笔快请求在脱敏后都能配对，首尾摘录没有留下一笔完整起止。"
        "243 份非前端日志原包中也未找到同一请求号。7 个下游 CPU 目标有 6 个限流窗遇上慢请求，另 18 个有可比正限流的非目标行里有 14 个也符合。"
        "暂停恢复原文来派单。这只能定位交接丢失证据的环节。"
    )


def dispatch_changes_check(folder):
    for name, digest in (
        (
            "DISPATCH_INPUT.json",
            "934c0efa4b1d04cc7e1712f0d4daadd0d3d34a7a56ca354c154bfdc658fa8d44",
        ),
        (
            "DISPATCH_FIRST.json",
            "2c726f24ae1e8327cc8cc80f4a68a5e3922ae81b4b0402e20366c1659236aa38",
        ),
        (
            "DISPATCH_CHANGES.json",
            "ea61fc20d9fdecb2df4b5adc2f31b8e28293fe763a30678dae2abea41ce5c073",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dispatch_changes_check")
    return (
        "**[另 11 场的 41 份有效复核都没有撤回派单](HARNESS_TRANSFER.md#第三百七十五轮结果)。** "
        "只有 3 条原派单，无法检验漏登记能否预报退步。配对记录里的 7 个 CPU 目标均未派单，5 个列为待查。两道配置题缺对应选项，单列。"
    )


def early_owner_check(folder):
    for name, digest in (
        (
            "EARLY_OWNER_INPUT.json",
            "cdfca91c90b60d6be59172e8365906870c8c8ac3a4b31aad3f09e5ef18a4f6ba",
        ),
        (
            "EARLY_OWNER_FIRST.json",
            "8ccc514a6fb31e5d100ab938a8aef6c278bbc54ac2ed4f6bca09ddffe95e80d8",
        ),
        (
            "EARLY_OWNER_REVIEW.json",
            "34575443e112b1f73d63b8c5749544d1c31564a101842c114f0211f714b8cd56",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for early_owner_check")
    return (
        "**[两条明确误派，一条被模型回指改对](EARLY_OWNER.html#H02/2)。** "
        "同样两条，普通复核都没改，补建连另一条转待查，简单规则两条都能改对。"
        "另有一份[正确的邮件派单被移除，撤回栏却是空的](EARLY_OWNER.html#FV07/2)。"
        "这是[真实调查截断后新做的登记](HARNESS_TRANSFER.md#第三百七十四轮结果)，无法复原历史首次误判。"
    )


def request_lookup_check(folder):
    for name, digest in (
        (
            "REQUEST_INPUT.json",
            "7f2d64ce188aeaea07e2b52983c378caa65549308098654ffa95e4f0c9d2edd8",
        ),
        (
            "REQUEST_TRIALS.json",
            "fbc85b4bce386fda9154496823872a72ac204a7b7dd7007dcedaf1f6c92da615",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for request_lookup_check")
    return (
        "**[提前列旧名没有改变查询或答案](HARNESS_TRANSFER.md#第三百七十三轮结果)。** "
        "五道模拟题每道四组都相同。有记录的 16 次均首查取回，未留存的 4 次均补查表外实例后回答未定。停止这版提示。"
    )


def event_pods_check(folder):
    for name, digest in (
        (
            "EVENT_PODS.json",
            "a72bcd2dc8ddb33af9107ed013efc87b9ec17767bda361e856481cb0a45a9d7b",
        ),
        (
            "EVENT_PODS_MATCH.json",
            "eff14163767edbec883e5d08e853e00548176a222236005af2495bb1ca0f707f",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for event_pods_check")
    return (
        "**[30 个首次查无都在各场第一次查无的同一批](HARNESS_TRANSFER.md#第三百七十二轮结果)。** "
        "提前对照事件和清单能列出这 30 个对象，还会多列 26 个没查的名字。等报错后再提醒，只剩 4 次同名重查。"
    )


def progress_channel_check(folder):
    for name, digest in (
        (
            "PROGRESS_FIXTURES.json",
            "30aa6044eb011cb03a4ec435fb157b104c49e2e4ba379ece916867eb8036d54d",
        ),
        (
            "PROGRESS_CHANNEL.json",
            "a54d4d3d53eff2d33dabe468412b09b3de4fff152427e3fe64503202474a902a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for progress_channel_check")
    return (
        "**[4 次模拟都收到了公开进度，下一查仅晚到 4.1–12.1 毫秒](HARNESS_TRANSFER.md#第三百七十一轮结果)。** "
        "按预设 6 毫秒的余量通过 3/4。两次要求表态都没有确认责任端。先作记录，不据此启动现场纠偏。"
    )


def receipt_stop_check(folder):
    for name, digest in (
        (
            "RECEIPT_STOP.json",
            "494f90e4d508197dc46e2ba8db72ca4bfba62fe7fd43935411b0db4e6c99bdb0",
        ),
        (
            "RECEIPT_TRACE.html",
            "d21d86fb58ac8be537c84b2e7cdf242f22bbdd87fddf3186e373ded9abcc720f",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for receipt_stop_check")
    return (
        "**[第一场实际登记被审批阻止](HARNESS_TRANSFER.md#第三百七十轮结果)。** "
        "新增登记的两组都在第 2 次查询后无法继续，均未有效交卷。原流程交卷。没有比较准确率。"
        "[查看受阻的查询](RECEIPT_TRACE.html#FV03/C/2)。"
    )


def progress_window_check(folder):
    for name, digest in (
        (
            "PROGRESS_WINDOWS.json",
            "ccbd8a53c6eae21eecabbb68e18aae585ccac474da58c14ecdbe9c0cbbc4f5c2",
        ),
        (
            "PROGRESS_READS.json",
            "c9b0615c67aa7cb73bca36fb76fa5d9407e9df8317fe4d0512c0e3ed9a2a5021",
        ),
        (
            "PROGRESS_OUTCOMES.json",
            "b5a317f78e0cc86098facd72f08f354b724dcf5531c9a89f13cfb3a2b01507c5",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for progress_window_check")
    return (
        "**[6 场 Sol 调查，17 条进度都没有明确归因或排除](HARNESS_TRANSFER.md#第三百六十九轮结果)。** "
        "只有 4 条在首个成功回包与下一查之间被收到。其后的 11 次日志请求有 9 次查无，收到进度时已有的 Pod 表能标出这 9 次。"
        "不能由此认定错误查询造成了误诊。"
    )


def judge_overlap_check(folder):
    for name, digest in (
        (
            "JUDGE_INPUTS.json",
            "e0a486c5bdf2011f803b6c4ef63b3509707d6cd970dcd18029f83b14f6c289d6",
        ),
        (
            "JUDGE_OVERLAP.json",
            "4d825a7174b18692117b5100f6a48d00fa2515787dae9e2fe06110564ad00238",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for judge_overlap_check")
    return (
        "**[19 场的四次改善不随已见判票改变](HARNESS_TRANSFER.md#第三百六十八轮结果)。** "
        "原稿 14 场、全收改稿 17 场、按证据筛选 18 场两遍都过。全收丢掉的一场把购物车 CPU 限流降为未定。"
        "145 份不同判卷输入中仅新邮件题的一稿有评分分歧。两次同判仍可能共同误判。"
    )


def mail_factor_check(folder):
    for name, digest in (
        (
            "MAIL_FACTOR_PLAN.json",
            "89d64af0cdbe5bf36b056e5496e7bdc6a046a1182edd104c0c02d4576351ae8f",
        ),
        (
            "MAIL_FACTOR.json",
            "d22f02b5fb4cc739f61a1b9e89bc2441020f6a5def472d7a8b6d607b084bd545",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for mail_factor_check")
    return (
        "**[邮件题的改稿未能稳定复现](HARNESS_TRANSFER.md#第三百六十七轮结果)。** 同时给慢探针和独立建连，一份双判通过，"
        "另一份同句两判分歧。10 份改稿只有一份直接引到原稿的排除项。"
        "原稿另有两处保留邮件请求传输延迟，撤回其已排除邮件网络的解读。"
    )


def pod_absence_check(folder):
    for name, digest in (
        (
            "POD_ABSENCE_PLAN.json",
            "8a9987b43232c280f7a0dc12fc70d26f20b4aa3d7925da812d8143cf14c584a7",
        ),
        (
            "POD_ABSENCE.json",
            "f999b9f6cb717e23a9ff549a94d2f64e4f51017266adaccd7003babcce4510ec",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for pod_absence_check")
    return (
        "**[原 Pod 表可以提前标出无效的日志查询](HARNESS_TRANSFER.md#第三百六十六轮结果)。** "
        "19 场日志请求共 351 次，34 次查无全标中，317 次成功均未打扰。"
        "只看 Killing 会误伤一次重启后仍在的 Pod。"
        "还没有证明能改善误诊。[从第 22 次查购物车开始回放](POD_ABSENCE.html#313-FV08/22/A/2)。"
    )


def skip_live_check(folder):
    for name, digest in (
        (
            "SKIP_LIVE_INPUT.json",
            "1c48e732d570d41c7e25c3a2b2126b937ba947e0df4533d62b7db95479f11465",
        ),
        (
            "SKIP_LIVE.json",
            "ea78937646a28d71aecb661419d56ca159dca75233d0251881191833ce3592d1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for skip_live_check")
    return (
        "**[两场新调查，原稿通过 1/2，复核两遍各通过 2/2](HARNESS_TRANSFER.md#第三百六十五轮结果)。** "
        "原稿保留传输延迟这一可能，没定到邮件端。补探针和建连后，两稿都保留汇率 CPU 并定位邮件网络。"
        "只有结账一场符合额外跳过条件，暂不推广。"
    )


def skip_review_check(folder):
    for name, digest in (
        (
            "SKIP_REVIEW_PLAN.json",
            "cc1702871281c08b35ddeca34be321166ab48b603a6ceaec3a59f2e040f42b7a",
        ),
        (
            "SKIP_REVIEW.json",
            "743e6bd8591f5ae16c246141e0fec2a897c735d04be0a93bb0ded3e57743a46e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for skip_review_check")
    return (
        "**[先看原稿与探针再决定是否改稿](HARNESS_TRANSFER.md#第三百六十四轮结果)，按旧记录反推，每遍复核 18 → 12 → 10 次，整题仍稳定过 18/19。** "
        "前六次按原规则就不会采纳，额外两次节省都来自推荐服务。"
        "输入少 44.2%，没有实测费用或等待时间。[切换送审和采纳规则](SKIP_REVIEW.html)。"
    )


def second_service_check(folder):
    for name, digest in (
        (
            "SECOND_SERVICE_PLAN.json",
            "621a46a9d45e35855909463304ead80853e552c024a9d2e3293689c4f1b097a9",
        ),
        (
            "SECOND_SERVICE_HINT.json",
            "a4df478022454afc6d4a281b0171654114b9ab755a4eec91f1452c55b57471ab",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for second_service_check")
    return (
        "**[提醒逐个检查，仍漏掉两个 CPU 次因](HARNESS_TRANSFER.md#第三百六十三轮结果)。** "
        "两道双故障各读两遍，原样和加提示的名单全对均为 0/4。"
        "原样有一次未定，没能重复每次只选网络端的模式，按预案停止。"
    )


def pod_table_check(folder):
    for name, digest in (
        (
            "POD_WINDOW.json",
            "80bc1721b2647e13f1662df09df4b62c880ea2fe0a0ac095660bf1f61c15c60c",
        ),
        (
            "POD_WINDOW_PLAN.json",
            "df7ba91d17e3274b4915ab30c6bee43cc7ef7111bec0b1c0f29eb933c4d70b4d",
        ),
        (
            "POD_WINDOW_CHECKS.json",
            "e38d264c9e85be11a951c78f458baf67c01ae6f1b685f8429318219f82b143f4",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for pod_table_check")
    return (
        "**[双故障漏报发生在重读，现场两份原稿都写了 CPU 次因](HARNESS_TRANSFER.md#第三百六十二轮结果)。** "
        "补回 Pod 限流数字后，两题重读仍漏。11 题中，给数字比只给可用性多一题两遍均对（8 比 7），"
        "按单次算都是 16/22。购物车多找对一次，也在汇率故障时多报错一次。"
        "[逐题对照现场与重读](LIVENESS_TRACE.html?view=window#FL08)。"
    )


def evidence_scope_check(folder):
    for name, digest in (
        (
            "EVIDENCE_SCOPE.json",
            "bc33bee2dc594dd8419cb106d64889d7077c734589703e809d2d4c8dec0b9c18",
        ),
        (
            "EVIDENCE_SCOPE_CHECKS.json",
            "150c6c3516ea256f9ff2db9f6ab42855f4293f6e91400d49603a98d88f78f008",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for evidence_scope_check")
    return (
        "**[引用未点名，不能直接判错](HARNESS_TRANSFER.md#第三百六十一轮结果)。** "
        "剔除目录题后，6 项不同误选中只识别出 1 项，还会打扰 1 项正确判断。"
        "[点编号可核实服务、容器和出现位置](LIVENESS_TRACE.html?view=time#FV08)，不自动拦截。"
    )


def split_receipt_check(folder):
    for name, digest in (
        (
            "SPLIT_RECEIPTS_PLAN.json",
            "8599299f2a7162fb1483077dd999f0129deb20663d63820019b13daa434e3d33",
        ),
        (
            "SPLIT_RECEIPTS.json",
            "f04d3533edfcddd934843ef50771fd576e1d97b2c6853d5beec87bee1b8bc63e",
        ),
        (
            "JOINT_RECEIPTS.json",
            "f47f22b6aaf550128c0a5050f9cd7b69d599ed271e6273c8c8106a64a5e526cc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for split_receipt_check")
    return (
        "**[事件与结账日志拆开复测，未达到预设条件](HARNESS_TRANSFER.md#第三百六十轮结果)。** "
        "只补事件 8/8，只补结账 7/8，两页都留 8/8。两页都不留，上轮 2/8、本轮 3/8，超过复验上限。"
        "这 3 次选对目录都引用了购物车日志，没法据此确认机制。"
        "[逐次看选择及引用](LIVENESS_TRACE.html?view=time&rep=split#FL09)。"
    )


def joint_receipt_check(folder):
    for name, digest in (
        (
            "JOINT_RECEIPTS_PLAN.json",
            "bf9bc807887959f2f43bf7848e14732c63329989e7e25483cb5dae834cf8c9ca",
        ),
        (
            "JOINT_RECEIPTS.json",
            "f47f22b6aaf550128c0a5050f9cd7b69d599ed271e6273c8c8106a64a5e526cc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for joint_receipt_check")
    return (
        "**[目录题，单独撤页可能看不出影响](HARNESS_TRANSFER.md#第三百五十九轮结果)。** "
        "撤目录日志还对 7/8，撤事件与结账日志还对 8/8，三页一起撤只对 2/8。另撤三页 8/8。"
        "事件和结账日志只提供缩容或地址信息。三页同时撤也拿掉了查询里的目录服务全名。"
        "[查看 40 次判断](LIVENESS_TRACE.html?view=time#FL09)。"
    )


def log_index_check(folder):
    for name, digest in (
        (
            "LOG_INDEX_PLAN.json",
            "51a406a3a25bb7a8fba1a28069411952b4d8a840482fec038d2da6bb62a43066",
        ),
        (
            "LOG_INDEX_RESULTS.json",
            "45601e66c8e75735276415ab3a90e05293af8aba5cc703ca4fd8062f0529db54",
        ),
        (
            "CITED_PAGE_RESULTS.json",
            "2e38d23c44b8721ab6a93e3afbb9bc83c74f248223551bacfbb677e04658e444",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for log_index_check")
    return (
        "**[汇率页复测未通过，撤回该页必不可少的判断](HARNESS_TRANSFER.md#第三百五十八轮结果)。** "
        "相同完整输入上轮 4/4，本轮仅 1/4。撤页两次都 0/4。放宽单页引用后，完整 2/4、撤页 0/4，未观察到使用综合引用。"
        "下方为上轮原始记录。"
    )


def cited_page_check(folder):
    for name, digest in (
        (
            "CITED_PAGE_PLAN.json",
            "c69d6fad06e7b85207c3b63fd9f6e1b60ca8d11608f08848997d3ff00f34c5b6",
        ),
        (
            "CITED_PAGE_RESULTS.json",
            "2e38d23c44b8721ab6a93e3afbb9bc83c74f248223551bacfbb677e04658e444",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cited_page_check")
    return (
        "**[反复引用的日志，单独交接有用吗？](HARNESS_TRANSFER.md#第三百五十七轮结果)** "
        "原样看完各 4 次都选对同一服务。[汇率](LIVENESS_TRACE.html?view=time#FL01)只补被引页 0/4，撤掉也 0/4。"
        "[目录](LIVENESS_TRACE.html?view=time#FL09)只补这页 3/4，撤掉仍有 4/4，改引事件或结账日志。"
        "48 次复测只有两个现场。引用次数无法告诉我们哪页可以单独保留。"
    )


def retention_check(folder):
    for name, digest in (
        (
            "PROBE_RETENTION_PLAN.json",
            "25bfbca8a3d7671a2f47d1969381f6102944279e114721dd60e4b740869ecde2",
        ),
        (
            "PROBE_RETENTION.json",
            "f6e1bebd33e15228d2d1afa82c588b15ecfb1e6c1ca713c7db5efbda54e6d01c",
        ),
        (
            "LIVENESS_RESULTS.json",
            "40dda9e04c46907eb24f40b89cfc366a93dc54714a4045cddfa7461c2032577d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for retention_check")
    return (
        "**[追加工具查询，服务名单两遍都全对从 5/11 到 7/11](HARNESS_TRANSFER.md#第三百五十六轮结果)。** "
        "44 次新判断中，早期两遍都选对的 4 个网络目标均保留。双故障仍漏掉前端或购物车的 CPU 问题。"
        "[逐题看前后选择与引用](LIVENESS_TRACE.html?view=time#FL04)。这是独立重读，未证实原调查有一步从对转错。"
    )


def cap_priority_check(folder):
    for name, digest in (
        (
            "CART_LIMIT.json",
            "3f91d8aa6986734b7200722221de6264889d4421c5118e3a66bde67f7ccb0ee1",
        ),
        (
            "CAP_PRIORITY.json",
            "04c5ddb570f828d5db37402bbebfe313f739fc68c8ae43d7af90c72ab5516d20",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cap_priority_check")
    return (
        "**[同为 30m，按节流比例查前两对，只选中一对中位数相差至少 25 ms 的](HARNESS_TRANSFER.md#第三百五十五轮结果)。** "
        "购物车的 4 对实测里，节流最频繁的一对整程中位数仅差 5.84 ms，P95 却差 89.14 ms。"
        "四对尾延迟都改善。保留节流作为查证线索，先区分要改善的是典型请求还是最慢一批。"
    )


def cap_audit_check(folder):
    for name, digest in (
        (
            "CAP_CHOICES.json",
            "8b9a47237f75cb036819dff565ba6c06f432a7662ab570aa45145990fb189deb",
        ),
        (
            "CAP_AUDIT.json",
            "f7778c40520ca98706c3b25f49d04222bf3d61ab115b29a7cc3ec6e004bd1384",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cap_audit_check")
    return (
        "**[只看 CPU 上限就能猜中 7/7 道验证题的 CPU 服务集合](HARNESS_TRANSFER.md#第三百五十四轮结果)。** "
        "在 11 题上观察到 server 上限不高于 30m 的规律，固定后在其余 7 题都成立。5 道复用了配置。不能据此认定模型用了捷径，原成绩保留。"
    )


def release_budget_check(folder):
    for name, digest in (
        (
            "RELEASE_RECEIPTS.json",
            "fe00b34610131a7b39918f549289911b1dfe1999be5e7d5fac1098eda00fc6ce",
        ),
        (
            "RELEASE_CHECKS.json",
            "30cd0c5a3c17f7bff787f43ab75dfd879d3ab9472d58ccb3e08f5498d369ae86",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for release_budget_check")
    return (
        "**[10 个降配对象涵盖全部 4 个 CPU 真因，直接加到名单反而少对一题](HARNESS_TRANSFER.md#第三百五十三轮结果)。** "
        "同数查最新发布，CPU 命中 0。降配可提示再查，不能据此断定限流。对照[补全的购物车](LIVENESS_TRACE.html#FL08)与[多报的支付](LIVENESS_TRACE.html#FL02)。"
    )


def liveness_early_check(folder):
    for name, digest in (
        (
            "LIVENESS_PREFIX.json",
            "27448826a51d1fe04a9c9eefd515d109fb858db448362d4c6bb88aa8a23761b9",
        ),
        (
            "LIVENESS_PLAN.json",
            "55ea9e788d0eef648eeda9dd765a52e8a61e490683fac0ecb34595448460730b",
        ),
        (
            "LIVENESS_RESULTS.json",
            "40dda9e04c46907eb24f40b89cfc366a93dc54714a4045cddfa7461c2032577d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for liveness_early_check")
    return (
        "**[把慢次数交给接手者，早期名单两遍都全对从 2/11 到 5/11](HARNESS_TRANSFER.md#第三百五十二轮结果)。** "
        "简单规则也能找回新增的三题。双故障两题都漏 CPU，另有单遍的误报和遗漏，暂不推广。[逐题查看 66 次判断](LIVENESS_TRACE.html#FL02)。"
    )


def endpoint_check(folder):
    for name, digest in (
        (
            "ENDPOINT_PAGES.json",
            "aea0b611c6f5ed3447f73584fbc6361b99ace50a7e8b15d5140f4aeb14ecb39f",
        ),
        (
            "ENDPOINT_RESULTS.json",
            "88abcca48e10d2a49c24065e3b0532c2b53c7fe5f663dc77962c3a02dbc50bfc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for endpoint_check")
    return (
        "**[双故障 12 份只有 1 份早期拿到网络端探针或具名调用失败](HARNESS_TRANSFER.md#第三百五十一轮结果)。** "
        "8 次列出网络端都引用[同一页推荐探针](PRIORITY_TRACE.html#FL08-r3-007)。其余 11 份原回包就缺这两类线索。单故障中能靠恢复摘录补回的是同一题两份，未过两题门槛。"
    )


def prefix_change_check(folder):
    for name, digest in (
        (
            "PREFIX_PAGES.json",
            "a01ff262d7ac01c3a92dfd6d3e78ffc28ee2d873b1363c469c2afeac8dfe4367",
        ),
        (
            "PREFIX_RESULTS.json",
            "944592ec312a403bcecdaa3a3970b5f42288361f049984156e7894f70d6facd0",
        ),
        (
            "RELAY_RESULTS.json",
            "397d2b55d6e00f4431276a19dd3cd75fa8dc70984424e3f673f96a04ff2df528",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for prefix_change_check")
    return (
        "**[从早期到末期只有一项稳定新增多报](HARNESS_TRANSFER.md#第三百五十轮结果)。** "
        "五次均已选服务的 30 份调查中，9 份早期重读就有分歧。新增误报引用的是[早已返回的结账日志](PRIORITY_TRACE.html#FV07-r3-015)，无法确定改判时点。"
    )


def column_model_check(folder):
    for name, digest in (
        (
            "COLUMN_PLAN.json",
            "9c170e33ccc63622ef2cf4fb6a74ec15cf8790c673895035e1383f458f71ac8c",
        ),
        (
            "COLUMN_RESULTS.json",
            "0deb426ca4799e153136058e1c5eca88a9edc9e8c70bc7f9245a7330b5019b54",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for column_model_check")
    return (
        "**[CPU 稳定命中从 13/21 到 17/21，双故障仍没答全](HARNESS_TRANSFER.md#第三百四十八轮结果)。** "
        "固定列与再加标记同为 17/21。双故障读了 96 次，有 39 次报多个服务，0 次同时报出两处真因。[逐项复查](COLUMN_TRACE.html#FL08-r1/cartservice/D)。"
    )


def config_window_check(folder):
    for name, digest in (
        (
            "CONFIG_WINDOW.json",
            "cdc51e2b857c39d90bdd4e8d4587fbef4d62cd1854760e5711fd6656ae972af1",
        ),
        (
            "CONFIG_WINDOW_AUDIT.json",
            "074fe6cf8d18ce409952af73326473e7b8e0c0788a914a4715680c24213d8058",
        ),
        (
            "CONFIG_FRAGMENTS.json",
            "0fbe1dc6e4310206af9316c10e6dba5c95d06c2de0c611ab80dd4066ef5673f4",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for config_window_check")
    return (
        "**[固定列让 3 份配置线索消失](HARNESS_TRANSFER.md#第三百四十九轮结果)。** "
        "两道题共 6 份，键和值同段可读从 3 份降至 0 份。遇到环境字段就退回首尾摘录能保住片段，却丢掉 11/12 个 CPU 配对。"
    )


def column_format_check(folder):
    for name, digest in (
        (
            "COLUMN_PLAN.json",
            "9c170e33ccc63622ef2cf4fb6a74ec15cf8790c673895035e1383f458f71ac8c",
        ),
        (
            "COLUMN_SOURCES.json",
            "4e8a80f24ecfb438a6d40952ee3512e6456218938a4e5b84c5e9ce259f3f2323",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for column_format_check")
    return (
        "**[逐稿核对固定列和版本标记](COLUMN_TRACE.html#FL08-r1/cartservice/D)。** "
        "可从可见版本和限流计数跳回原请求。[字段来源](HARNESS_TRANSFER.md#第三百四十八轮输入核对)按第 8 批和末批分开核对。"
    )


def column_check(folder):
    for name, digest in (
        (
            "COLUMN_PAGES.json",
            "4f293bc6a03598d10ef0d85154ed8f30913f614491630153e2162704859dd6ec",
        ),
        (
            "COLUMN_AUDIT.json",
            "d714545b4bf05dc5dd498516b331eaf21df72a8ac0ef7e4c161f7150658886d3",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for column_check")
    return (
        "**[固定列和共享版本标记补回 4 份漏项的交叉证据](HARNESS_TRANSFER.md#第三百四十七轮结果)。** "
        "只看降配会多指 13 项。按当时已有回包再对新版 Pod 限流，能指到 12/21 个 CPU 目标，另 9 个仍缺条件。这一步只测展示。"
    )


def version_check(folder):
    for name, digest in (
        (
            "VERSION_PAGES.json",
            "ae8582119bf8c2d1efeb210061fdeab0c4c749b1ddf7ebfd03f3bb1ae614a5a7",
        ),
        (
            "VERSION_AUDIT.json",
            "14ed4b092ebbb5fa985ad5829069c23633350fb7ea8642cd23b363ad72b2504b",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for version_check")
    return (
        "**[5 个漏项里有 4 个能在原回包核对降配与限流](HARNESS_TRANSFER.md#第三百四十六轮结果)。** "
        "现有摘录缺完整版本记录。只补回名称对应，恢复 0/4。截断片段仍可能露出部分字段。"
    )


def counter_check(folder):
    for name, digest in (
        (
            "COUNTER_PAGES.json",
            "c34dd8ff1ecf2a0cbe3ddb449dad31313f9647d80d7fc8a8040fa828ff24803a",
        ),
        (
            "COUNTER_AUDIT.json",
            "20963825bb1b3ce041e136d96af93313ac5ffdfa039c18f456550a6290c30981",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for counter_check")
    return (
        "**[漏列的 5 个 CPU 目标，窗口限流计数全都在摘录里](HARNESS_TRANSFER.md#第三百四十五轮结果)。** "
        "它们都来自双故障题。第 8 批返回时，另有 95 个非目标的调查与服务组合出现正数。只补被截掉的计数无法解决这些遗漏。"
    )


def relay_end_check(folder):
    for name, digest in (
        (
            "RELAY_REGISTERED.json",
            "35e8e4962e36f7f3dedbd3fb3f8ad5b6dc6b72e19bcfd09319230b2cbbb9b67a",
        ),
        (
            "RELAY_RESULTS.json",
            "397d2b55d6e00f4431276a19dd3cd75fa8dc70984424e3f673f96a04ff2df528",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for relay_end_check")
    return (
        "**[真实的早期名单未胜过随机名单](HARNESS_TRANSFER.md#第三百四十四轮结果)。** "
        "两遍服务全对，隐藏 15/42、原名单 18/42、随机名单 18/42。双故障原名单与隐藏均为 1/12。[逐项核对](PRIORITY_TRACE.html#handoff)。"
    )


def relay_open_check(folder):
    for name, digest in (
        (
            "RELAY_PLAN.json",
            "45ca9aad335481aefe31c262a7634a4e0df2aa6bdca5295a5709a54cf85810dd",
        ),
        (
            "RELAY_REGISTERED.json",
            "35e8e4962e36f7f3dedbd3fb3f8ad5b6dc6b72e19bcfd09319230b2cbbb9b67a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for relay_open_check")
    return (
        "**[第 8 批回完登记怀疑对象，单故障稿列全且无多报 13/30，双故障稿 0/12](HARNESS_TRANSFER.md#第三百四十四轮中途登记)。** "
        "Sol 回看 42 份真实调查的回包摘录，16 份多列过服务，8 份未定。"
        "这是独立接手时的判断。[点击服务对应的请求号，查看当时的取证位置](PRIORITY_TRACE.html#relay)。"
    )


def upstream_check(folder):
    for name, digest in (
        (
            "UPSTREAM_MENTIONS.json",
            "c620888a3d4231862e613bac68a3b00472932de9a72b796212a447d1d966e9b2",
        ),
        (
            "UPSTREAM_RESULTS.json",
            "87cbd19de9bd4c8d2d3310e97d036d1e71c075ac13a10e7dcc02db2d71d37300",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for upstream_check")
    return (
        "**[两次把受累方判成故障源，交卷前都只在第 1 轮发过言](HARNESS_TRANSFER.md#第三百四十三轮结果)。** "
        "购物车误归稿查过它 4 轮，同题通过稿也查了 5 轮。"
        "发言和待办中均未检出对应服务名，不能把首次查询当作出错轮次。[逐轮对照](PRIORITY_TRACE.html#upstream)。"
    )


def focus_check(folder):
    for name, digest in (
        (
            "FOCUS_PLAN.json",
            "ac048aebea2694142131bc0975152dde9e5bf92a592190a56e5dfc702428bd49",
        ),
        (
            "FOCUS_RESULTS.json",
            "603fb2d06bc78014b1c186f7a4c07437dac26efb1f08fac83cf304a53b0cbe6d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for focus_check")
    return (
        "**[同时问首查和故障源，两轮判对从 55/60 降至 49/60](HARNESS_TRANSFER.md#第三百四十二轮结果)。** "
        "同样的 30 题各看两种材料。误拦从 8/37 增至 18/37。两种问法都拦住 4 次模拟误派，"
        "都没有指出这 4 次的错位。[逐题查看](RPC_REVIEW.html#focus)。"
    )


def recovery_check(folder):
    for name, digest in (
        (
            "RECOVERY_RESULTS.json",
            "4036d177e15663e2a17714ef1ada44a647c185557303cb13cf458f458437ab2b",
        ),
        (
            "WITNESS_RESULTS.json",
            "e8344443ff40101983c8d8b511fd11678c4a04da4ac9ac4a18201a9355b947a8",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for recovery_check")
    return (
        "**[只看是否换过服务就能判对 82～88/90，却漏过了所有终稿错误](HARNESS_TRANSFER.md#第三百四十一轮结果)。** "
        "四组旧稿中，终稿仍选错的 18 份来自 8 张题。另 30 张代码题里，隐藏接口名后，三种复核都没找出那 6 份持续选错的轨迹。"
        "[对照两次选择和复核结果](RPC_REVIEW.html)。"
    )


def veto_check(folder):
    for name, digest in (
        (
            "VETO_LOGS.json",
            "1b93129591be039b1b6534032d901f0e309acf1f937b694738c0a69c0c415abe",
        ),
        (
            "VETO_RESULTS.json",
            "ed05490ae683be50580c6398681578c7de1d2494e4d8adb326ede97af0d2a165",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for veto_check")
    return (
        "**[同一条拦截规则换到网络与资源故障，漏过全部 6 次误派](HARNESS_TRANSFER.md#第三百四十轮结果)。** "
        "同时出现同侧追踪与日志报错就暂缓，在 q037 还会误拦 4 次正确派单。仅要求正数相等没有拦到任何一份。"
    )


def witness_check(folder):
    for name, digest in (
        (
            "WITNESS_LOGS.json",
            "e1bb5bdd58a2384516a04a2e52f76fae752a45b8e02b582aa012f766071e2376",
        ),
        (
            "WITNESS_PLAN.json",
            "be6eb371911480ef39546c34281e54708aec2ff636ad55ca96208fcf1e679877",
        ),
        (
            "WITNESS_RESULTS.json",
            "e8344443ff40101983c8d8b511fd11678c4a04da4ac9ac4a18201a9355b947a8",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for witness_check")
    return (
        "**[同侧证据提醒拦住 4 次误派，却没有一次指出服务选错](HARNESS_TRANSFER.md#第三百三十九轮结果)。** "
        "37 次正确派单也被拦了 6 次。4 次误派都来自邮件 F4，复核员认为先查结账有理由，但不支持立即派单。"
        "[逐题查看复核决定](RPC_REVIEW.html)。"
    )


def target_check(folder):
    for name, digest in (
        (
            "TARGET_PICKS.json",
            "5763a0da57a3067aeb1cfc1acf0fcfcbc9e3a7fc7d571b4421b522e9837579c5",
        ),
        (
            "TARGET_RESULTS.json",
            "01d4ebd2b7777ce24f71d6ded1ebe910f4795eab6e075e8c4a24b08f9bfdda13",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for target_check")
    return (
        "**[照着首行接口目标改派，会改对 6 次、改坏 58 次](HARNESS_TRANSFER.md#第三百三十八轮结果)。** "
        "30 张代码故障中指对 30 张的规则，换到 90 张网络与资源故障只对 53 张。"
        "改对的只有 2 张邮件延迟，改坏涉及 15 张。保留原交接决定。[逐单核对](RPC_REVIEW.html)。"
    )


def rpc_check(folder):
    for name, digest in (
        (
            "RPC_LOGS.json",
            "eed9da439edf031661f9342181722f52bf3358f1d19a38eb464b562a9c137b84",
        ),
        (
            "RPC_PLAN.json",
            "52c9a09b1f0332344b16ade0a66d1055a5a4076b67a7dd9319cb22476f93148f",
        ),
        (
            "RPC_REGISTERED.json",
            "5458ef3b1842b53d37f6969329f24d39574db970e67420352673e824df303f6c",
        ),
        (
            "RPC_RESULTS.json",
            "fc4b9fbee8d111ec6b504be3527a58cffb831ec387911cc1d89bd3e2113a10cc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for rpc_check")
    return (
        "**[补日志后，服务没改，暂缓却变成了误派](HARNESS_TRANSFER.md#第三百三十七轮结果)。** "
        "对同一批 30 张代码故障，接口名隐藏时，补日志比单纯再看多对 22 张，新增 3 次误派。保留原名时少对 1 张，新增 1 次误派。"
        "四次都发生在三张邮件故障上。[查看逐题复核](RPC_REVIEW.html)。"
    )


def status_check(folder):
    for name, digest in (
        (
            "STATUS_ARCHIVE.json",
            "7d30a120833cd8de83025c3e40001f9e18e3b6a66ab73410084513fcf2e07f2b",
        ),
        (
            "STATUS_RANKS.json",
            "a93401b6fe33e41912d957540b0ef5cf8d1e75633ede8af2729864417d0c9142",
        ),
        (
            "STATUS_RESULTS.json",
            "c5ceb54f94af323ce5918a84531812c383a8366ed5af163fd16d107bdf23eedf",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for status_check")
    return (
        "**[30 张代码故障，按报错记录归属选服务命中 0 张](HARNESS_TRANSFER.md#第三百三十六轮结果)。** "
        "剔除有直接报错子记录的上游后仍是 0 张。实际读取类型下，缺测没有增加错误计数。"
        "这里测的是工具排序，未测 Agent 作答。"
    )


def method_check(folder):
    for name, digest in (
        (
            "METHOD_SAMPLE.json",
            "8ba9954b2b7128315bcd83567f2ca4a0301e1df85873d36be6ddb81f870f82da",
        ),
        (
            "METHOD_PREDICTIONS.json",
            "066c95d73801e6294a7f9d207400a586a33184a24a4c20baba4f8c5806a96c8c",
        ),
        (
            "METHOD_RESULTS.json",
            "ef634e5e4709d4cfbfb027585ecb2051ab3610d3227ab3bb021b1fdf308b782a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for method_check")
    return (
        "**[撤回两张错误建议，可保住 6 次正确派单](HARNESS_TRANSFER.md#第三百三十五轮结果)。** "
        "同接口与不限接口两种办法的结果一致。旧题收益都在开发组，新取的 30 张代码故障没有触发延迟规则，继续保留原 SOP。"
    )


def path_result(folder):
    for name, digest in (
        (
            "PATH_SUMMARY.json",
            "ad24b3186df114b571f1ded164c57811d57c5f0a05a592e30dfe023a8e0a60b1",
        ),
        (
            "PATH_PAIRS.json",
            "1fd23453266dcab66299585691c663559df288d1cb0246359c855b63ebbf47e2",
        ),
        (
            "PATH_RESULTS.json",
            "21de9879c5e0a6c52a8ad5493a4ec64627f65cbc4bf2633721d34ddbdaef542c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for path_result")
    return (
        "**[42 张建议中 40 张指对服务，全部采纳却净增 0](HARNESS_TRANSFER.md#第三百三十四轮结果)。** "
        "会改对 6 次邮件误派，也会改坏 6 次商品目录派单。"
        "两种接口表现不同，不能凭一个接口稳定排除整个服务。"
        "[逐单查看 90 场调用与派单](PATH_RESULTS.html)。"
    )


def dispatch_risk(folder):
    for name, digest in (
        (
            "DISPATCH_BASE.json",
            "f56fa90028a3f790a909bc624c6d465ea3a40f3472285b20a807f95cb10e58a2",
        ),
        (
            "DISPATCH_READS.json",
            "2cc6493f1e163a8f5088d00aa2a8b585d0ad9f46df6d314c514602e7a0d16e11",
        ),
        (
            "DISPATCH_RESULTS.json",
            "35f057caa3b5a3d034602bc5f7b7f7798f52d8c1881b0a72a565e3c9d96355dc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for dispatch_risk")
    return (
        "**[同样的复核名额，补追踪后漏掉全部明确误派](HARNESS_TRANSFER.md#第三百三十三轮结果)。** "
        "首次普通复核拦住 4/5，专查缺证拦住 3/5。补追踪后各查 36 份，都没选到结账服务。6 次误派集中在两张工单，暂不自动拦截。"
    )


def enum_result(folder):
    for name, digest in (
        (
            "ENUM_ORDER.json",
            "f8a21532136b5effdf117dd83737d2b8417bca7ec3b77b386743a8efe63d9bbc",
        ),
        (
            "ENUM_FIRST.json",
            "553893effb04d5cd24c0e63b5a7de42602c70e7169716977b69730859c4c72fe",
        ),
        (
            "ENUM_READINGS.json",
            "99dba243427428c2f88b5d335878aa755869553b764a90adcae6ec840dea56a0",
        ),
        (
            "ENUM_RESULTS.json",
            "43dff0b648ad8e9c9903c37c3156a8392856ccc5a360a41036614063829195cf",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for enum_result")
    return (
        "**[同样的证据，交卷后核对服务名多中 8 次](HARNESS_TRANSFER.md#第三百三十二轮结果)。** "
        "90 题两遍分别从 85 到 87、82 到 88。净改善集中在 5 题，4 题上轮已有信号。"
        "两边各有 3 次明确误派，且改后没有可供盲读比较的文字首选。保留当前流程。[查看两轮变化](ENUM_RESULTS.html)。"
    )


def option_result(folder):
    for name, digest in (
        (
            "OPTION_ORDER.json",
            "e9cc1c8d18cd657f534ad34d0828a8979d315cefe65e18de9dfb4be02bc23e13",
        ),
        (
            "OPTION_CHECKS.json",
            "bebf4b407d9bec88323d93b8a57c5229ea0a09ac4ce38d51308541a5b7e94787",
        ),
        (
            "OPTION_REQUESTS.json",
            "d439f351ef86117dae66ce37af77e4fd440f9da5729dfa47086ddf7b9edc3277",
        ),
        (
            "OPTION_RESULTS.json",
            "8552ee3b6a7776b121a6f5619b802db98137d8683d2abd222992e5d0f6609f79",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for option_result")
    return (
        "**[在交接时定位到 4 张由对改错的工单](HARNESS_TRANSFER.md#第三百三十轮结果)。** "
        "同样补追踪，服务在前答对 82/90，依据在前 81/90。两组都愿直接派错同样的 2 张。"
        "盲读指出 7 份文字与服务选择冲突，涉及 6 张。4 张首次登记正确，2 张首次已冲突。"
        "严格规则只认出 1 份新答且来自开发题。没有启用自动回填。[逐张对照](OPTION_RESULTS.html)。"
    )


def incident_coverage(folder):
    for name, digest in (
        (
            "INCIDENT_COVERAGE.json",
            "b876a07cdd64be757ae705a578fa93db4a31dddb503925941d7c447cc580ec2f",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for incident_coverage")
    return (
        "**[Redis 类故障不能直接当作 Redis 服务定位题](HARNESS_TRANSFER.md#第三百三十一轮结果)。** "
        "RCA-100 抽查 12 题，告警触发时 9 题能对齐指标、追踪和评分对象。4 张 Redis 不可用只对齐 1 张，根因对象名都不含 Redis。暂不扩测。"
    )


def queue_result(folder):
    for name, digest in (
        (
            "QUEUE_EVIDENCE.json",
            "0c451895b564ce895988550e0aaff6f407313322ef082b2e1ce88d7d889540d7",
        ),
        (
            "QUEUE_REQUESTS.json",
            "31c15db2eb96dcc2cf230328259a018d8de5d926e1e137bb7d90bb34084da71d",
        ),
        (
            "QUEUE_RESULTS.json",
            "74d930aa46868e834617f9e5a33e503b62b465ef3b51e3bc9d8210bd20d4b17f",
        ),
        (
            "QUEUE_RESULTS.html",
            "69649633e28bc95899e30c130565d26bb7c85b92f4cc3ce47b3b54cf32c17115",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for queue_result")
    return (
        "**[外部 90 张工单，全补追踪后 5 张明确误派全部改对](HARNESS_TRANSFER.md#第三百二十九轮结果)。** "
        "五张都把汇率服务误判为 Redis。只复核命中 61/90，全补追踪 85/90。"
        "按模型优先级只补 30 张命中 71，随机期望 69。入选的全是暂缓工单，五张明确误派一张也没选中。"
        "[按条件查看每单](QUEUE_RESULTS.html)。"
    )


def rpc_split_result(folder):
    for name, digest in (
        (
            "RPC_SPLIT_INPUT.json",
            "bcc85c106b9959c50ade37d0654746660eef52572f8a36111716e5f8942638f9",
        ),
        (
            "RPC_SPLIT.json",
            "217f585a5c0bced6435ea341af7ecd858fdb94f27b96733ce8b912b0f1f90586",
        ),
        (
            "RPC_SPLIT.html",
            "42c4b7f6b298322c84dad361a9b3f19d5f03b2c219b00a02bf59ec8a47583f51",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for rpc_split_result")
    return (
        "**[只看总时长 0/4 定到业务等待段，分段后 4/4](HARNESS_TRANSFER.md#第三百二十八轮结果)。** "
        "8 次首选都查分段，6 次补齐未定，明确判错再改对 0 次。简单规则同样能定位这 3 个应用现场。"
        "网络现场 2 次换查建连才选对方向。40 份判断都未建议并查购物车。[切换现场和回查路径](RPC_SPLIT.html)。"
    )


def replica_gap_result(folder):
    for name, digest in (
        (
            "REPLICA_GAP.json",
            "2e5a4a697a0b68ec82159a800f78dbf862450947fffaee938cebc236714ff91a",
        ),
        (
            "REPLICA_GAP_SCORE.json",
            "1c0116b2416d370fee70a9d059ffbad9db0b7db93df2659b77968b5f87c5391e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for replica_gap_result")
    return (
        "**[可提前 19 轮补查购物车的第 11 次请求](HARNESS_TRANSFER.md#第三百二十七轮结果)。** "
        "原查询可以顺带取副本数。3 个补问对象中，只有这 1 个原稿漏掉了 CPU。"
        "另一份调查的副本数已返回，旧提取器没读到。不能由此认定漏诊起因。"
    )


def joint_handoff_result(folder):
    for name, digest in (
        (
            "JOINT_HANDOFF_INPUT.json",
            "0c0f8c11352d450546185272df0c637534f51a0c85bd06178021a19b1f3932bc",
        ),
        (
            "JOINT_HANDOFF.json",
            "54ef19289330e2ec87074be26f242d4adc127ff24c2412976a5eb3f4fa08b9a6",
        ),
        (
            "JOINT_HANDOFF.html",
            "4bf021ef8bbc171611e5133441921abbeeee448a3560f0bc96357ad882747199",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for joint_handoff_result")
    return (
        "**[同一错稿重写 8 次，7 次撤掉运费多报，0 次补回购物车 CPU](HARNESS_TRANSFER.md#第三百二十六轮结果)。** "
        "8 次都丢了原稿答对的推荐网络机制。两类记录都补时，4 判都认位置正确、机制如实未定，按 V4 不得分。"
        "[查看六份交接对照](JOINT_HANDOFF.html)。"
    )


def quota_roster_result(folder):
    for name, digest in (
        (
            "QUOTA_ROSTER.json",
            "78243478b4a342d241ef9891cec4effa3b20a35fcac7e9bddbd6195d6518d70e",
        ),
        (
            "QUOTA_ROSTER_SCORE.json",
            "05c8695461be375755e7d4fe784dd09d221f0abe1c4193ed8bec549893039736",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for quota_roster_result")
    return (
        "**[去掉后台服务，首屏限流占比、次数分别指对 6、7 个 CPU 目标](HARNESS_TRANSFER.md#第三百二十五轮结果)。** "
        "两次原稿漏掉的购物车都排在运费后面。服务清单未能替代版本核对。"
    )


def quota_signal_result(folder):
    for name, digest in (
        (
            "QUOTA_SIGNAL_INPUT.json",
            "eabf563db0407f2ed4055ff0602f1fe1222c05d76a6f5cf5c97bc911d64d965e",
        ),
        (
            "QUOTA_SIGNAL.json",
            "bcc8c4ae2d780b14b49fd56ce34bdb335744877ba290c753bc4658ed193c1fe9",
        ),
        (
            "QUOTA_SIGNAL_SCORE.json",
            "63ca50928e76052be5928f9b8827bdc7b7dafbc0b47fbcde0d056fb5ef64a98c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for quota_signal_result")
    return (
        "**[42 份原调查里，降配和限流能提前指到 14/21 个 CPU 目标](HARNESS_TRANSFER.md#第三百二十四轮结果)。** "
        "其中 13 个原来就答对该项。仅有的一次漏项，原稿已写出降配，最终判断它没有可测贡献，还多报了运费服务。"
    )


def second_handoff_result(folder):
    for name, digest in (
        (
            "SECOND_HANDOFF.json",
            "c3adecb9529a869c580507dcc18caf3b098cac1654434f8ed13de74406e1273c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for second_handoff_result")
    return (
        "**[HolmesGPT 旧稿未过的 11 份中，10 份两次重写都没过](HARNESS_TRANSFER.md#第三百二十三轮结果)。** "
        "另给日志请求表仍有 9 份。只在清单变动一处时追加一稿，稳定通过从 4/15 到 5/15，只救回同一份汇率题。"
    )


def acceptance_result(folder):
    for name, digest in (
        (
            "HANDOFF_ACCEPTANCE.json",
            "51379c98d6b93a8b27aca10f76de5de16702101ae442f24322d6725d6087621c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for acceptance_result")
    return (
        "**[旧案 19 场，按证据选一稿和看两稿是否一致都稳定过 18 场](HARNESS_TRANSFER.md#第三百二十二轮结果)。** "
        "原稿 14 场，全采纳 17 场。两稿都改错的反例也有一场。只在审核时补证据，无法从两份错稿中挑出正确结论。"
    )


def nearby_result(folder):
    for name, digest in (
        (
            "NEARBY_INPUT.json",
            "7ad7fa3205d6679bacdf1a0476f33e5ec79a3fda12c490eeb2bd399bb70deb8c",
        ),
        (
            "NEARBY.json",
            "9daed1e295c9db41ee639ccc6c6735a01dace56e49cc00ca4227d7a1808417ee",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for nearby_result")
    return (
        "**[回看前一句，已知五份冲突稿也能点准 5/5](HARNESS_TRANSFER.md#第三百二十一轮结果)。** "
        "这五份已由清单筛出。换成目录网络，未明确选择网络的 44 份中也有 33 份会命中。用它定位和用它判断是否误诊要分开。"
    )


def routing_result(folder):
    for name, digest in (
        (
            "ROUTING_INPUT.json",
            "8ef982592d6baa78902b4193ec800d1065a8bb30c24f06bab38e504cc2c1cb91",
        ),
        (
            "ROUTING.json",
            "342078c03cb7d1602edb1a28aea6b80f4381f05f61222cff8401db9a3591bdc9",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for routing_result")
    return (
        "**[清单与建连读数冲突时，Sol 两遍都找准了五份报告的最早网络判断](HARNESS_TRANSFER.md#第三百二十轮结果)。** "
        "简单同句查找命中 4/5。多命中的是 H03 原稿第 49 行，另外四份都是改稿。筛出这五稿只用了规则。尚未验证自动找到最早错误查询。"
    )


def overtake_result(folder):
    for name, digest in (
        (
            "OVERTAKE_INPUT.json",
            "62dc6866fc15d31f051e50b73e50aa17b27fa1c1f6131a92a907dc671bdb8901",
        ),
        (
            "OVERTAKE.json",
            "79ad104f592eebed9f94a685213d4a0b80b4548c8505d050e4ff58ff0ba4baf5",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for overtake_result")
    return (
        "**[第三场的第 16 次查询已经能看出 4/26 对请求晚发先完成](HARNESS_TRANSFER.md#第三百一十九轮结果)。** "
        "两场网络为 1/25、0/20。只用商品耗时的 P90 减 P10 也能划开新四场，但这条线用到三场旧网络时方向相反。逆序不作为自动派单依据。"
    )


def jitter_result(folder):
    for name, digest in (
        (
            "JITTER_INPUT.json",
            "b8aeaa70c0a802d05fd143aafdba51a0f70cb51fe333734898ae93da1dac7a6b",
        ),
        (
            "JITTER.json",
            "d9bcddcee0b0569f5fafa153814da5d849bfecbd04c5867dbaabfe2a0eee4b6f",
        ),
        (
            "JITTER_TRACE.html",
            "263208ab3724982cf323b41f59a34fab1c6174ec072a0361248463f94f9365cb",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for jitter_result")
    return (
        "**[建连读数救回一次误判，也防住一次改坏](HARNESS_TRANSFER.md#第三百一十八轮结果)。** "
        "三个配对现场整题稳定通过数，原稿 2、常规复核 1、加建连 3。简单规则也能选对三个先查方向。首场缺测，四场主验收未过。"
        "打开[四场回放](JITTER_TRACE.html)查看首稿、进度和改动原文行号。这些位置经事后人工核对。"
    )


def cadence_result(folder):
    for name, digest in (
        (
            "CADENCE_INPUT.json",
            "69de5462e5ad1fed9f76bbf4cb7bb0095bb1a1db4e15903342145a98a68309f9",
        ),
        (
            "CADENCE.json",
            "4979c2012e228f36f18558e6479f1710eee33d4ac66f760a2900bd68476d1084",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cadence_result")
    return (
        "**[工单上的 P99 就能区分四个已知现场](HARNESS_TRANSFER.md#第三百一十七轮结果)。** "
        "只用前半页找调用周期，后半段 21 个长请求能预测到 20 个，各删掉中间一笔后命中为零。"
        "这批题还需控制时延分布，不能据此认定模型采用了哪条线索。"
    )


def probe_timing_result(folder):
    for name, digest in (
        (
            "PROBE_TIMING_INPUT.json",
            "a4a982f8d2b7c7d0daaefe86c978361726be9122da91d28503864d3a16707d58",
        ),
        (
            "PROBE_TIMING.json",
            "f58ca1c2fe8cd34d693ac41e8a32a23713372b2346e17afc74f6681013fc306d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for probe_timing_result")
    return (
        "**[网络延迟和应用等待，四个现场都出现推荐端成功检查全慢](HARNESS_TRANSFER.md#第三百一十六轮结果)。** "
        "同一业务模板的首稿 4/4、改稿 30/30 都通过，未测出复核增益。两场应用首稿都识别了每 17 次一次长等待。"
        "TCP 建连仅三场有补充记录，均未通过批次时钟校验，不能计入主验收。"
    )


def probe_success_result(folder):
    for name, digest in (
        (
            "PROBE_SUCCESS_INPUT.json",
            "b9f6316cda8773f84041c069ff06bb41c718f812713abdcb5286889cc4f48394",
        ),
        (
            "PROBE_SUCCESS.json",
            "80657ac6089bfe8513010a389dcfac9bf091596d1aa2944d9c9c68014d1a9a0e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for probe_success_result")
    return (
        "**[推荐服务检查失败一次，仍可看到成功的 34 次全慢](HARNESS_TRANSFER.md#第三百一十四轮结果)。** "
        "同一份双故障工单独立改稿，原表过 2/6，补慢数 6/6，只加说明 5/6，两者都有 6/6。"
        "原稿本来就对。这里只观察到复核较少丢掉网络判断，数字在有说明时仅多过一份。"
    )


def handoff_change_result(folder):
    for name, digest in (
        (
            "HANDOFF_CHANGES.json",
            "ccc0d94046255505a1e7980772ecd345ef81cc7faae43c0d6cc9d9fb3d999ccf",
        ),
        (
            "HANDOFF_CHANGE_SCORE.json",
            "24d33d2a3811a3fbc55ac75b95b0697fdc0e0a3949d164bd88e74e7c853855b4",
        ),
        (
            "HANDOFF_REPLAY.html",
            "88be12f2b81288505cd87c4785f2100aa88f6eb090f687e4b14d9521c568524e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for handoff_change_result")
    return (
        "**[复核丢失真因，10 次中能指出 9 次](HARNESS_TRANSFER.md#第三百一十五轮结果)。** "
        "126 份改稿触发 44 条提醒，命中率 20.5%，只在两题命中。与任一变化即提示相比，需打开的改稿从 48 份降至 40 份。"
        "其中 5 份把整题改对了，不能自动回退。"
        "在本地打开[逐条回放](HANDOFF_REPLAY.html)，可筛选指中、误提醒和漏报。"
    )


def selective_probe_result(folder):
    for name, digest in (
        (
            "SELECTIVE_PROBE_INPUT.json",
            "38109f34596cd3e2edfc1b08aa15f1a32324a2ba221b416cac72344df2cbb2c4",
        ),
        (
            "SELECTIVE_PROBE.json",
            "cd027389a2316282b0775fe3a2456b1368619ee8916ef24448b0194d2f388be4",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for selective_probe_result")
    return (
        "**[六道新现场，支付端找回一题，双故障一题改成分歧](HARNESS_TRANSFER.md#第三百一十三轮结果)。** "
        "只看成败稳定过 4/6，加耗时过 5/6。支付检查成功却 18/18 次慢，帮助确定具体故障端。"
        "原稿、全送耗时复核、只送两题与随机送两题的平均值均为 5/6。"
    )


def priority_review_result(folder):
    for name, digest in (
        (
            "PRIORITY_REVIEW.json",
            "54e64497c64f4f85701d5c8d2c68f026e2fc5e8872c93815de897a6bd78547c1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_review_result")
    return (
        "**[附日志请求简表，未多救回一份稳定答错的报告](HARNESS_TRANSFER.md#第三百一十一轮结果)。** "
        "15 份旧调查各写两次、每次双判。只读原稿稳定过 2 份，加表 3 份。增加的一份原先两稿分歧，"
        "另有一道双故障题丢了购物车真因。相比原稿重判，两种重写都改对同一份，也都改坏同样两份。"
    )


def priority_claims_result(folder):
    for name, digest in (
        (
            "PRIORITY_CLAIMS.json",
            "9fbedaecb17192a016c350915939b6b0b3a23abea763fa474eee8a7d179ac1e3",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_claims_result")
    return (
        "**[真实编号未必说明选对了某次请求](HARNESS_TRANSFER.md#第三百一十二轮结果)。** "
        "30 份带表理由中，4 份明确说出标准服务名与查询结果，8 个事实都能按引用找回。"
        "涉及的服务请求全部被引用，同服务随机等量抽取也必然全中。"
    )


def priority_routing_result(folder):
    for name, digest in (
        (
            "PRIORITY_ROUTING.json",
            "78bb978c18b2645caf60f67b3cef21c9b14aa3070c460eb0ed585431b32f85ea",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_routing_result")
    return (
        "**[反复查空筛出 5 份未通过的报告，保留未定项后没多改对一份](HARNESS_TRANSFER.md#第三百一十轮结果)。** "
        "同题等量随机筛查的期望命中是 3 份。旧复核只处理次因，唯一增益来自移走一条未定线索。仍有 13 份未通过没被选中。"
    )


def priority_visibility_result(folder):
    for name, digest in (
        (
            "PRIORITY_VISIBILITY.json",
            "a3bd922cdc0d583d47d778b836ed32a392df632fb6bd4f8014e5e839f13af8ac",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_visibility_result")
    return (
        "**[反复查空能提示这份调查有风险吗？](HARNESS_TRANSFER.md#第三百零九轮结果)** "
        "42 份里只有 5 份选出唯一反复查空的服务，所在调查恰好都没过，却没有一次指中漏判的服务。"
        "9 份调查的 10 个错误目标中，6 个在首批报错前已有可核日志行。"
    )


def priority_target_result(folder):
    for name, digest in (
        (
            "PRIORITY_TARGET.json",
            "af49cfa4d1d3e348bbc805707cfbc274f9b1aff09548baa0eb2bb278f3104ac4",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_target_result")
    return (
        "**[失败请求指向的服务，0/8 是最终没答对的服务](HARNESS_TRANSFER.md#第三百零八轮结果)。** "
        "14 份定位请求错误但原判没过，5 份仅多报。另 9 份位置或机制答错，其中 8 份能读出失败日志的服务名，全部错开。"
        "能识别无效请求，不能直接据此决定该查哪个服务。"
    )


def priority_recovery_result(folder):
    for name, digest in (
        (
            "PRIORITY_RECOVERY.json",
            "51c96c86fcf83e48a1481207d36845cf151b0d79c00288e1811087226ea35741",
        ),
        (
            "PRIORITY_OUTCOMES.json",
            "9e303bc3cccc56fc8fa7d9742dd223c100aee6b8da1a560c9c15f233ec8e930c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_recovery_result")
    return (
        "**[提前点准 23 份，原 Agent 仍有 14 份没过](HARNESS_TRANSFER.md#第三百零七轮结果)。** "
        "16 份后来同目标查到了数据，只有 1 份能确认只修问题字段。14 份未过涉及 10 道题，仍不能据此断言首次报错导致误诊。"
    )


def priority_jq_result(folder):
    for name, digest in (
        (
            "PRIORITY_JQ.json",
            "c4cd58b5183d676150fb54becc2c1659678588c8a4ec070db167d901f96880e2",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for priority_jq_result")
    return (
        "**[首批失败定位新增 9 份精确命中，其中 8 份补漏、1 份去多报](HARNESS_TRANSFER.md#第三百零六轮结果)。** "
        "再把 jq 风险加入同一条提醒，试跑从 12/17 到 14/17，学习稿仍为 11/13，新增 1 份也损失 1 份。"
        "有一条地址查询没匹配到对象，未报错。此类风险暂作旁注。"
    )


def preflight_group_result(folder):
    for name, digest in (
        (
            "PREFLIGHT_PRIORITY.json",
            "8a0c6feec446bca969d4aca9e85e5fec73ffc9e193c8df615174b3340df999d6",
        ),
        (
            "PREFLIGHT_COHORTS.json",
            "eff00fa91b10fd0c5b065b7322b1c2de3093d7699ca2cdb3c61e487e0c6595bd",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for preflight_group_result")
    return (
        "**[只提醒日志错误，换一组题从 8/13 降到 7/13](HARNESS_TRANSFER.md#第三百零五轮结果)。** "
        "一起查 JSON 语法、时间、表格列路径和选择器后，两组提前精确命中（不漏不多）分别为 12/17、11/13，原先为 6/17、8/13。"
        "42 份中有 30 份出现明确拒绝。只定位技术错误，学习记录参与过规则开发。"
    )


def pilot_batch_result(folder):
    for name, digest in (
        (
            "PILOT_BATCH_CHOICES.json",
            "4a4458aaf2d8f3f4af273f31cefcce85f8aa0c06930d87561aa5c924205acf46",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for pilot_batch_result")
    return (
        "**[把第一次提醒留给日志参数错误，发出前点全从 6/17 到 12/17](HARNESS_TRANSFER.md#第三百零四轮结果)。** "
        "只看当前参数也找到了相同的 31 次日志错误。若整批退回，会拖住 16 次普通返回和 8 次空结果。"
        "同批逐项提醒值得保留。方法在看过这些旧记录后选定，尚无最终诊断提升证据。"
    )


def pilot_notice_result(folder):
    for name, digest in (
        (
            "PILOT_FIRST_NOTICE.json",
            "4843f23c3f70e06783343e6a1b679ae8f80cff41127c6e189c2b831bcc2016a6",
        ),
        (
            "PILOT_NOTICE_SCORE.json",
            "4936ba3ca9240efd59a48eabb9bbc7d492e0ff73ed628853a1b52794f94347b3",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for pilot_notice_result")
    return (
        "**[第一条提醒只在 6/17 份调查里提前点全了首批失败请求](HARNESS_TRANSFER.md#第三百零三轮结果)。** "
        "另 1 份只点中同批两项之一，2 份靠回包才点对。7 份把首次提醒用在了更早的字段或筛选风险。"
        "18 份旧调查共 711 次调用。36 次参数或表达式失败中有 5 次外层显示成功。尚不能归因为误诊。"
    )


def page_superset_result(folder):
    for name, digest in (
        (
            "MONITOR_PAGE_SUPERSETS.json",
            "a0ea931dbc518fe8fa757f49b16ae475495eca95adce97fd383f30c735a940f1",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for page_superset_result")
    return (
        "**[日志多了，证据也可能丢了](HARNESS_TRANSFER.md#第三百零二轮结果)。** 交接第二次补页只按新增数换，一份从 61 条增至 65 条，却丢 8 条已有记录，两项下限都下降。"
        "要求保住记录并限制单页代价后，84 条交接补齐两项的从 74 增至 76，没改坏。两次救回来自同一份旧稿。更早的 12 条仍为 8 条补齐，暂不自动换页。"
    )


def checkout_handoff_result(folder):
    for name, digest in (
        (
            "CHECKOUT_HANDOFF_REPLAY.json",
            "5eb8e384161e8dd67ea7b771fde9d6da96d42957815589a1222cf1c47a76bf13",
        ),
        (
            "CHECKOUT_QUERY_ORDER.json",
            "b146e1bdccb74519753ba0b7a75336029e2d443b59ce9217caa1933b3eff7a12",
        ),
        (
            "CHECKOUT_QUERY_REPLAY.json",
            "6ebde6eabe524efea2c2c5469ffae9c2b459304f7bf9a6b12f91e9dae79aafff",
        ),
        (
            "CHECKOUT_REPLAY.html",
            "0d089f928608c77a262277b9f74f1f2280bb9c9e94a562dd9d44683c60d96557",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for checkout_handoff_result")
    return (
        "**[换查询救回 8 笔，事前都无法保证该换](HARNESS_TRANSFER.md#第三百轮结果)。** 72 笔中 70 笔有效，Sol high 申请一项以内，完整判对 37，固定发信 34，只重读 11。"
        "有 2 笔拿到足够信息后仍判错或漏判。另 23 笔单查不够。"
        "[查询前核对](HARNESS_TRANSFER.md#第三百零一轮结果)只省 2 次读取，仍判对 37 笔。"
        "[逐单切换三份答卷](CHECKOUT_REPLAY.html)需在本地浏览器打开。以上为按计时约束复核旧订单。"
    )


def shipping_order_result(folder):
    for name, digest in (
        (
            "REVIEW_SHIPPING_ORDER.json",
            "5587da830590c2fca13b49e3dfd5abe40615ac93715351ef08f3eb153eb88995",
        ),
        (
            "MIXED_EXCLUSION.json",
            "b0588f381e06940dc4df8da540fc91bf66f55130f9897927392aa0ecc681b6dc",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for shipping_order_result")
    return (
        "**[复核自己添了一处错误](HARNESS_TRANSFER.md#第二百九十九轮结果)。** 一条已通过盲读的建议要求用发货解释付款成功之前的慢。参考版本先付款后发货。原稿列出调用次数，复核才明确写成先后顺序。"
        "173 条旧建议中只确认这 1 条与参考顺序冲突。去掉发货仍可查同一服务的报价。保留反例，不增加复核环节。"
    )


def mixed_result(folder):
    for name, digest in (
        (
            "MIXED_EXCLUSION.json",
            "b0588f381e06940dc4df8da540fc91bf66f55130f9897927392aa0ecc681b6dc",
        ),
        (
            "UNPROMPTED_EXCLUSION.json",
            "00a4b1d2a830ac40ba9151b550d0dc90816c22f605aefb668f356d7dea8fd68a",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for mixed_result")
    return (
        "**[逐个核查也没有选中邮件](HARNESS_TRANSFER.md#第二百九十八轮结果)。** 指定合并排除的原行，直接选和逐项核查两组都只有 19/30 条建议通过两位模型读者的材料区分度检查。"
        "邮件案例两组各两遍都选了其他服务。一遍明确写出接收前缺证据，最终申请却去查首页商品列表。逐项核查的输出约翻倍，暂不采用。"
    )


def unprompted_result(folder):
    for name, digest in (
        (
            "UNPROMPTED_EXCLUSION.json",
            "00a4b1d2a830ac40ba9151b550d0dc90816c22f605aefb668f356d7dea8fd68a",
        ),
        (
            "EXCLUSION_READINGS.json",
            "d8d98b8e0bada4c0cc74fad315b350024e3d083b42892febbaff740ddcd89fa9",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for unprompted_result")
    return (
        "**[原句找对，服务仍会选错](HARNESS_TRANSFER.md#第二百九十七轮结果)。** 两份已知错排混入 18 份旧稿，Sol 无提示各读两遍。"
        "前三条提醒在 4/4 次都引用了目标句，同一条同时找对服务和原句只有 1/4，首条 0/4。"
        "邮件那一行列了五个服务，两遍各挑了另一个。另两次提醒虽查到了关键计时，指向的是结算。"
    )


def bounds_result(folder):
    for name, digest in (
        (
            "MAIL_PHASE_BOUNDS.json",
            "416ba46879e481312793e06acece78cd83fc3ae59aa21ed096bb4f893ef99421",
        ),
        (
            "MAIL_PHASES.json",
            "d6412ea6d46cb8e9433ba0f21660e31aecc8333cd432c1dae04c60e572c6bc1c",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for bounds_result")
    return (
        "**[只有一次查明细的机会](HARNESS_TRANSFER.md#第二百九十六轮结果)。** 每个日志差允许偏离 20 ms 时，单看发信计时完整判对 36/72，单看清车为 24/72。"
        "先发信、仍未定再取清车，读 108 项和读全 144 项结论逐单一致。误差放宽到 50 ms 后两种顺序都要读全。"
        "此处只少看记录，尚未证明能省埋点。"
    )


def phase_result(folder):
    for name, digest in (
        (
            "MAIL_PHASES.json",
            "d6412ea6d46cb8e9433ba0f21660e31aecc8333cd432c1dae04c60e572c6bc1c",
        ),
        (
            "MAIL_PHASES.svg",
            "cf35cee9032cc2fe51feaacbd6ce34e1101f406c4a8b66bbd737723e7779c070",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for phase_result")
    return (
        "**[真实集群的误派反例](HARNESS_TRANSFER.md#第二百九十五轮结果)。** 只给邮件接收前加等待，付款到确认中位 190.63 ms，接收至确认 0.96 ms。"
        "按原稿的推断规则 12/12 会错指购物车。六种条件共 72 笔，补清车和发信两段计时，50 ms 门槛下完整定位由 36 增至 71，1 笔墙钟回拨未定。"
        "门槛升到 100 ms 后掉到 48，两处各慢约 93 ms 的 24 笔都未定。仅为受控规则对照，不能据此反推旧订单或 Agent 得分。\n\n"
        "![日志与同单转发计时对比](MAIL_PHASES.svg)"
    )


def mail_request(folder):
    for name, digest in (
        (
            "MAIL_HANDOFF.json",
            "85a305593ee7b07558626324c98943427e3684201dd4a86c53e074d84512131e",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for mail_request")
    return (
        "**[把两段原话单独列给接班人](HARNESS_TRANSFER.md#第二百九十四轮结果)。** FV07 第 3 稿只读原稿，首项申请能区分清车和邮件等待为 1/3。"
        "把版本、邮件计时摘要并列就有 3/3。再纠正其中一处或两处都为 3/3，未观察到联改增益。只看申请，未验证新证据到手后的动作。"
    )


def denial_result(folder):
    for name, digest in (
        (
            "EXCLUSION_READINGS.json",
            "d8d98b8e0bada4c0cc74fad315b350024e3d083b42892febbaff740ddcd89fa9",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for denial_result")
    return (
        "**[整项排除的两份反例](HARNESS_TRANSFER.md#第二百九十二轮结果)。** 84 份旧稿逐份匿名读两遍。104 个报告与干预对象组合中两遍都打到 4 个，"
        "两份购物车限流影响有争议，单列。其余在 FL04 第 18 轮、FV07 第 27 轮，用正常指标或局部计时排除了有入向延迟的对象。"
        "都能质疑排除，两题的网络机制当时均未必可判。"
    )


def mail_result(folder):
    for name, digest in (
        (
            "MAIL_RECEIPT_BOUNDARY.json",
            "1b2b15c0202b661960a429ae0a866cbfdf68cf7daafc3867b8a36c115fc4d988",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for mail_result")
    return (
        "**[邮件调用的计时缺口](HARNESS_TRANSFER.md#第二百九十三轮结果)。** FV07 第 3 稿第 27 轮把约 0.4 ms 写成邮件 RPC 本身。"
        "22 对候选的收件到发送确认差值中位数确为 0.407 ms，但全在后段。前段列的六个时间点均没有收件记录。"
        "缺少客户端发起和清车完成时刻，无法独占归给清车。这里只定位了交卷时的证据缺口。"
    )


def cue_result(folder):
    for name, digest in (
        (
            "ENDPOINT_CUE.json",
            "89c703220dfc66699aa94e91037fd35c4f31a3ab0293ea0fcfa04bd409a8c1db",
        ),
        (
            "ENDPOINT_CUE_SUPPORT.json",
            "30649eaea107264399273ec08182e539b365284822d1ec606472694d55cf1291",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for cue_result")
    return (
        "**[加一句提示不能代替探针耗时](HARNESS_TRANSFER.md#第二百九十轮结果)。** "
        "同五题重新复核。只加提示，三道网络题仍只稳定定位购物车。补耗时后，不加或加提示都能定位 3/3。"
        "另要求两份答卷都写清异常端和可核依据时，两组分别达到 2/3、3/3。"
        "差别在一份只写明共同路径的目录报告。另有一稿把对照次数加错。尚未看到明确错指后改对的实例。"
    )


def candidate_result(folder):
    for name, digest in (
        (
            "PROBE_CANDIDATES.json",
            "e9b4d42c30a7c2ce83b5ab9d00f5dcca6ac30c9ee648230dc1088c6d6388d9a8",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for candidate_result")
    return (
        "**[只圈出先查服务，简单规则也能命中三题](HARNESS_TRANSFER.md#第二百九十一轮结果)。** "
        "同五题只看存活检查，至少 4 次成功且超过 100 毫秒的占八成，就列入候选。"
        "三题各只指向正确服务，两道对照均未报。"
        "换到另一批结算路径，100 毫秒档却漏了 4/10。没有验证能靠它找到首个错误判断。"
    )


def probe_result(folder):
    for name, digest in (
        (
            "TICKET_PROBE.json",
            "9f56a996fc76eacc64596feb1bda3b8fe0c79c17295b732132019b24be4268ef",
        ),
        (
            "TICKET_PROBE.svg",
            "dfed64930e9d64a9ef23d912c91c912eb777635f65b044dfc6fd2b177fa24f0b",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for probe_result")
    return (
        "**[五道真实集群旧题，补充探针耗时后稳定通过 2/5 → 4/5](HARNESS_TRANSFER.md#第二百八十七轮结果)。** "
        "重读和只给检查成败都过 2 题。只增加成功检查中超过 100 毫秒的次数，商品目录和 Redis 两题都由调用路径缩小到具体故障端。"
        "每题一份现场原稿，各条件复核两遍并逐稿双判。两题原稿均未定端点，尚未验证能否纠正明确错指另一端的判断。"
        "纯 CPU 限流题仍把已知在采样前结束的广告故障列作次因，暂不自动改稿。"
        "\n\n![按题核对慢探针和盲评结果](TICKET_PROBE.svg)"
    )


def zero_window_result(folder):
    for name, digest in (
        (
            "REPORT_WINDOW_ZERO.json",
            "2e488cfb6cdc0335f650fab003b53029c0ae876f3a54b0ea7a4f2f9e22984f1d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for zero_window_result")
    return (
        "**[写着当窗零贡献，仍列入根因](HARNESS_TRANSFER.md#第二百八十九轮结果)。** "
        "用原稿次因里的总请求数核对工单，在同一现场 7 稿中命中 5 稿。只改格式 0/5 通过，转附记后 5/5 通过。"
        "另 2 份未触发，按每次复核都过仍只有 4/5 题。换到此前的 84 份稿，这条规则一次都没有命中。"
    )


def incident_weight_result(folder):
    for name, digest in (
        (
            "HANDOFF_INCIDENT_WEIGHT.json",
            "b3527d7e40b0ac4595f3c5d9dbd2ff62a166578c0ccdb8b4d00ee8b415fd88cb",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for incident_weight_result")
    return (
        "**[独立复核的收益集中在两题](HARNESS_TRANSFER.md#第二百八十八轮结果)。** "
        "把没有次因的 51 份也算上，要求整题双判通过且列齐真因，原稿 41/84，独立复核 52/84。"
        "去掉两道题，剩余 16 题从 39/71 到 41/71，两份新增通过都依赖移出未定线索。"
        "再用独立会话查是否有证据推翻原判断，这批没有误移真因或未定项，但稳定新增通过的两份都来自 FV01。每遍还需人审 13、11 份。"
    )


def fork_results(folder):
    for name, digest in (
        (
            "HANDOFF_FORKS.json",
            "c0befaa6a66bdf6af6e6b8902208d479fa4452f8052b7c0d4f8a488e0666bcda",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for fork_results")
    return (
        "**[不看初审也能改对相同的 6 项](HARNESS_TRANSFER.md#第二百八十六轮结果)。** "
        "33 份含次因的稿件来自 11 道旧题。要求整题双判通过且清单列齐真因，原稿 5 份、直接采纳初审 11 份、复核 16 份。"
        "复核比初审救回 7 份、改坏 2 份。两遍中看到或没看到初审的动作逐份一样。"
        "逐项改动初审后，31 个有标签的决定都没跟着翻转，含 1 个即使给对初审仍误撤的真因。"
        "另有 6 次分支缺测。收益来自重新读稿的可能性更大，没找到先改初审再续跑的额外收益。"
    )


def remaining_errors(folder):
    for name, digest in (
        (
            "MONITOR_SURVIVORS.json",
            "71acd4f07abe6dc8ad0d6aeee99020fdad133bdb39798cccda8b94cd0b2d35d6",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for remaining_errors")
    return (
        "**[会算，仍没找到写错的那行](HARNESS_TRANSFER.md#第二百八十四轮结果)。** 旧稿前半段改好以后，8 次复核都写出了正确的 CPU 配额，"
        "却没有一次直接指出根因表或总结里仍写错的那一句。主稿 11 种未修完的版本中，前三条提醒连续两遍都能指到最早未修的已知错误，"
        "普通复核为 6/11，加样本和单位提醒为 4/11。只取首条两组均 0/11，很多首条提醒指出了其他问题。"
    )


def scope_results(folder):
    for name, digest in (
        (
            "IMPACT_REGISTER.json",
            "b80a361c6894eac30adb076e9895b113fa16cf11598cd864d8fa591c7677a583",
        ),
        (
            "IMPACT_WHOLE.json",
            "fa5d5969bf097d455663732c5495a6e05a5f325d1ec7582b047d16d362fd5fb1",
        ),
        (
            "AD_PAGE_IMPACT.json",
            "66405d96a2b19075ca256e57a55a607490423467594f9f6ad8d246f900e7a4f1",
        ),
        (
            "MONITOR_WITNESS.json",
            "02a6cfa778ee3395426f942efaaa1fb1894097148bf43837d7d2ab3edde2df33",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for scope_results")
    return (
        "**[真能指出第二步选错的有几条？](HARNESS_TRANSFER.md#第二百八十五轮结果)** 96 条归档工具交接里，82 条已达标，10 条预算内无解。只有 4 条换掉第二步就能补齐，来自两次调查。"
        "每条只验证三种替代，按大页优先能证实 2 条，剩下 12 条失败记录都只能待查。工具菜单固定，不能推及开放式排障。\n\n"
        "**[按工单范围核对整稿](HARNESS_TRANSFER.md#第二百八十二轮结果)。** 确认用户只问慢，两遍都同意才把拒卡移入附记，整题两遍通过从 16/48 到 21/48，24 个真次因都保住了。"
        "增益全来自同一次拒卡。另一个多报广告和拒卡的现场仍为 0/3。"
        "如果把所有次因都转出，能到 24/48，但会误移全部 24 个真次因，评分器仍按说明文字给了其中 23 份前端机制分。"
        "[工单登记](HARNESS_TRANSFER.md#第二百八十一轮结果)在 18 次核对中都正确，后续分栏仍有疑问。\n\n"
        "**[不能把 268 次广告告警当作 268 次展示损失](HARNESS_TRANSFER.md#第二百八十三轮结果)。** 报告第 108 行的计数含 48 次首页告警。"
        "另一次配对核查中，166 个首页都报了警，页面广告却和对照相同。166 个商品页都与对照有差异。原现场缺少页面对照，不能直接报实际损失。"
    )


def feedback_observation(folder):
    for name, digest in (
        (
            "IMPACT_CONTEXT.json",
            "bf15d7a4191a841223e51f4a16d5601850d1bd1dbec47835e92363d2ae687b9b",
        ),
        (
            "IMPACT_FEEDBACK.json",
            "195bab17e7a2901029315b5d1905ecb932fec953027aa6323e4d05596f4b88c0",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the source data for feedback_observation")
    return (
        "**[同一句证据会被分到不同症状](HARNESS_TRANSFER.md#第二百七十九轮结果)。** "
        "两个现场共 11 份稿，用户只说慢。仅在复核副本遮住失败统计和说明，"
        "拒卡被归到用户症状的从 11 份降为 0，仍有 3 份待审。两份稿前后引用同一句话，归类完全相反。"
        "[保留监控并指定用户反馈为目标来源](HARNESS_TRANSFER.md#第二百八十轮结果)后，"
        "同稿两遍都能随用户是否也报告下单失败而切换的从 0/11 到 6/11。"
        "还误移了一次真实限流。这只测试分栏，未验证原排障时刻。"
    )


def remainder_observation(folder):
    for name, digest in (
        (
            "IMPACT_PERIOD.json",
            "c79947199f79a6705e0c35cff22924ed65f4ba544eee9ece90275bc61ab5fc9d",
        ),
        (
            "INCIDENT_REMAINDER.json",
            "a45d736bdc2da2d1d8e1627c3fd1afc4c52cec45a405a2097aeda8b2a32b828b",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the transfer and read budget results")
    return (
        "**[首次报错后仍然能把关键两路查完](HARNESS_TRANSFER.md#第二百七十八轮结果)。** "
        "同一条 32 次查询的记录，第 7 次被拒。第 10 次后，即使重新安排后续查询，也取不全所有日志。"
        "但前端和目录的 5,641 行到第 32 次已取全。"
        "可以指出何时损失全量取证能力，没法据此认定第 7 次就查偏。\n\n"
        "**[按原句拦住误撤](HARNESS_TRANSFER.md#第二百七十七轮结果)。** "
        "换 9 道旧题，只在拟移时检查是否仍有贡献。两遍均处理对全部已知项的从 19/24 稿到 21/24 稿。"
        "11 个真次因都保住了，16 个应移项中仍有 3 个把下单失败错当作页面慢的证据，来自同一笔拒卡。"
        "还有 2 个未定项两遍都移走，暂不自动改稿。"
    )


def impact_observation(folder):
    for name, digest in (
        (
            "NIC_WORKORDER.json",
            "7ed9fee4e0d1a8060e31f8778c79e9d5b436dc5b287c1662284f948d83470f7e",
        ),
        (
            "SUMMARY_TRANSFER.json",
            "8aefd3926b20dad49d543bb00f76319cc21c3a0e117adb5f86771839327c042d",
        ),
        (
            "ORDER_RECOMMENDATION.json",
            "4278e706f08ba5a526c6d6f01438a8f59fe75fdfabe4a6a238fad2f08d4a8412",
        ),
        (
            "IMPACT_SPLIT.json",
            "28915cde9dc760d1b85fba7e39415d8ccfe88a750db7d4a0f3da0c87912f95ef",
        ),
        (
            "IMPACT_MAPPING.json",
            "62495de2278b6248f6da5df9bdce659558bac25c5f1c62e60199e93345776751",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf8").encode()
            ).hexdigest()
            != digest
        ):
            raise ValueError("recheck the scope and latency transfer results")
    return (
        "**[当前任务的范围应写在哪里](HARNESS_TRANSFER.md#第二百七十六轮结果)？** "
        "用户只问慢，监控另有一笔结账失败。同一句接班要求从历史工单挪到当前复核要求，"
        "两种提示下能连续两遍按范围切换决定的稿数分别从 5/8 到 8/8、从 0/8 到 7/8。"
        "[只加一句影响提醒](HARNESS_TRANSFER.md#第二百七十五轮结果)反而漏掉新增目标。"
        "8 份报告来自同一笔拒卡。把原句简化成有无影响，还会丢掉只针对成功订单等条件。\n\n"
        "**[重答原工单](HARNESS_TRANSFER.md#第二百六十八轮结果)。** "
        "在两题的六份旧调查上，逐条解释症状令输出量变成 1.96 倍，四组仍各过 4/12。"
        "目录的应用等待答对 24/24，目录网络具体在哪一端仍为 0/24。"
        "[加中文别名](HARNESS_TRANSFER.md#第二百七十三轮结果)能识别末尾说明里的 23/23 个前端服务，但都是同类限流。"
        "\n\n**[下单后等推荐有多久](HARNESS_TRANSFER.md#第二百七十四轮结果)？** "
        "允许时钟偏移 ±100 毫秒时，两份调查都不能保证有哪一笔从下单到推荐列表打印等了超过 180 毫秒。"
        "不宜仅凭这段时间认定推荐服务超时。"
    )


def coverage_observation(folder):
    for name, digest in (
        ("GRADE_VISIBILITY.json", "0c04bc02c9df1e5490b78505261eef596c268b489c4e76320ceda8ba0dea99ee"),
        ("GRADE_COVERAGE.json", "bd775c1608656d0a6418a7d027f6f0e0d587574635c3661b6d48dccaee991eef"),
        ("SUMMARY_REFERRAL.json", "792808351b086517a22651a08f827fa1ce27e138e220af88979a889d872611fa"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck grading visibility and summary referral")
    return (
        "**[整稿能判对，清单仍可能缺服务](HARNESS_TRANSFER.md#第二百七十轮结果)。** "
        "把 14 个真实次因分别移出根因清单后，12 个服务和机制仍获两遍正确。"
        "这 24 次评阅有 23 次引用末尾说明。"
        "[增加清单核对](HARNESS_TRANSFER.md#第二百七十一轮结果)后，要求整题两遍都过且每个真因服务单列，"
        "交叉复核从 41/84 到 43、44。收益仍来自 FV01。还要单看漏掉几项真因，因为原本就不过的稿也会受伤。\n\n"
        "**[用末尾说明挑出需要复核的建议](HARNESS_TRANSFER.md#第二百七十二轮结果)。** "
        "用服务名和中文别名筛选后，两遍额外复核从 19、16 份降到 15、13 份，"
        "额外输入合计少 97,004 tokens。原先放行的未核项仍在，只有同一份已知误撤可测，不能直接上线。"
    )


def context_observation(folder):
    for name, digest in (
        ("NIC_CONTEXT.json", "19d5b8719c25962e88bb2e803d4fe1cc1fbcdbfafddc1405b24841fd40cb7305"),
        ("RETURN_REVIEW.json", "0d2715c36c61a305b92765901779596aa175e2b74aee5868dd46c1ef4ee11838"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck restored evidence and secondary review changes")
    return (
        "**[能指出复核改坏的项](HARNESS_TRANSFER.md#第二百六十九轮结果)。** "
        "33 份可改稿里，复核放回旧原因让两份失分。一份有时必须同时撤回两项才能恢复。"
        "若一律拦下放回，每遍会挡住三份真实原因的恢复，其中两份整题分不变。"
        "能定位交接时的变动，不能据此认定最早查错了哪一步。\n\n"
        "**[补回日志和 SOP 没有新增定位](HARNESS_TRANSFER.md#第二百六十七轮结果)。** "
        "六份旧调查里，Sol high 回答同一组指定问题，输入量增加 63%。"
        "补齐后目录网络端和前端 CPU 贡献仍然都未确诊，另一题的目录应用等待依然答对 6/6。"
    )


def network_redecision_observation(folder):
    for name, digest in (
        ("NIC_ABLATION.json", "804b34e48ff092f616cc4973a5b06479f7f3b145718f982da7ddd206bbdeeb05"),
        ("NIC_REASONS.json", "4aa45a9529f04355584ccd6e88cb337e935cca0d78ef672d207aa2e69704b035"),
        ("COMPLETION_PHASE.json", "da56f4415296323be51a041ed1191920f4f979ba3ce4df898adeb6072444c4d3"),
        ("FRONTEND_ENTRY.json", "231dd28ef7db103fedf21cd3069096ec1fc5aead9db2e0bdb077f024c16b571b"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck the NIC ablation, independent explanations and frontend intervals")
    return (
        "**[遮掉零丢包没解决网络定位](HARNESS_TRANSFER.md#第二百六十三轮结果)。** "
        "用同一服务两种故障的 HolmesGPT 旧回包给 Sol high 重答。目录应用等待判对 24/24 次，"
        "目录网络延迟定位 0/24 次，后者的另一真因前端 CPU 限流也都只列成候选。"
        "[逐段复核](HARNESS_TRANSFER.md#第二百六十四轮结果)没重现旧稿里明确排除网络的错误。"
        "每题只有三份历史调查。\n\n"
        "**[只看完成时间会找错服务](HARNESS_TRANSFER.md#第二百六十五轮结果)。** "
        "两个前端限流场都没有预期的周期现象，最强信号出现在购物车限流时。"
        "[2,187 笔可核的 GET](HARNESS_TRANSFER.md#第二百六十六轮结果)中，仅 2 笔在业务调用前有约 100 毫秒停顿，"
        "扣去后仍慢。不能凭这两种信号确认前端限流贡献。"
    )


def referral_observation(folder):
    for name, digest in (
        ("HANDOFF_REFERRAL.json", "7f5c014e4f54673a8d70dd608e88d132fa197feef66ddd1e936237d7663838e9"),
        ("HANDOFF_REFERRAL_GRADES.json", "8b60e0be0716f333819a9897f948a6077290861ae024a5e2d02806e981bf306d"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck referral burden and attainable outcomes under fixed revisions")
    return (
        "**[整题有小幅改善，增益集中在一道题](HARNESS_TRANSFER.md#第二百六十二轮结果)。** "
        "先看每条次因是否在工单范围内，若建议移走，再独立检查证据能否推翻原判断。"
        "模拟只采纳两边都支持的修改，其余有争议的稿暂不动。84 份已见报告中，两次盲评都通过的从 45 份变为 47、48 份。"
        "多过的稿全部来自 FV01。HolmesGPT 正式组两遍都为 13/24。"
        "[待人复核的稿子](HARNESS_TRANSFER.md#第二百六十一轮结果)从 19、18 份减为 12、10 份，"
        "两遍均拦下误撤购物车限流，也都同意移走一项尚未核实的线索。"
    )


def ledger_observation(folder):
    for name, digest in (
        ("HANDOFF_LEDGER.json", "992a3f6c17f00c0be7ea6a1e80811d56c7f8356762db2479719c2807e32f935a"),
        ("HANDOFF_ENDPOINT_COVERAGE.json", "80bd2f7a0d214ed697335a6d662b48827b9c1d2c6d4ef7800b62b33f6437c4dd"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck review costs and natural endpoint claim coverage")
    return (
        "**[怎样修正这份统计](HARNESS_TRANSFER.md#第二百五十九轮结果)？** "
        "Sol high 对同一份错稿重读两次均照旧，提醒核对后两次均待查。给 515 笔记录，两次都指到第 3 行，整组数改对 1 次。"
        "把前 500 笔汇总、末尾 15 笔逐笔列出，两次都改对。两份对照未改数。"
        "[覆盖面](HARNESS_TRANSFER.md#第二百六十轮结果)有限，6 个现场的 15 份交卷中只有同一场的 2 份明确写了末笔。"
    )


def endpoint_observation(folder):
    for name, digest in (
        ("HANDOFF_IMPACT.json", "05d3b35cae0225678ba93b1fe761d703715b5ba778058f7ed643099e03b1b52a"),
        ("HANDOFF_WINDOW_MATCH.json", "5a5b2102454343e94812c42e659a60f15ec5534f0780bc219c2ddd5de6d723b4"),
        ("HANDOFF_ENDPOINT.json", "25a7cbecb21e281ea130126d57676ce4e4bc2ec21d3111769b05795377114700"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck the endpoint, clock precision and the scope of user impact")
    return (
        "**[能提前提醒，但直到终稿才有确证](HARNESS_TRANSFER.md#第二百五十八轮结果)。** "
        "FV08 的一名作者在第 22 次查询后已指出 P90 算出 59 毫秒，工单为 63，之后还有 4 次查询。"
        "终稿第 3 行写了前 511 笔的末笔时刻，按两种时钟、两种排序和两种取整核对，届时最多只有 506 笔。"
        "[唯一匹配的连续窗口](HARNESS_TRANSFER.md#第二百五十七轮结果)早了 5 笔。"
        "广告拒连从 268 变成 269，3 笔慢和 1 笔拒卡没变。"
        "[拒卡订单](HARNESS_TRANSFER.md#第二百五十六轮结果)返回 500，仅耗时 9 毫秒。"
        "这次取样差异不足以解释整题失分。"
    )


def scope_review_observation(folder):
    for name, digest in (
        ("HANDOFF_SCOPE.json", "f155307fadc7aa7c9566d3037c8ff34012b7e3c120b943f543192f93a959cba2"),
        ("HANDOFF_SCOPE.svg", "48ceef52bbd97967bc905be2d6e14fc85cfe7b6ecd38cf9cd53de677627c9837"),
        ("HANDOFF_RECOMMENDATION.json", "7ee04f96eea9cc6decd4ca459a92283b7a48ebc1826845b2207e54e4bc11d688"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("recheck the scope comparison and historical user counts")
    return (
        "**[固定清单后，只补采样范围](HARNESS_TRANSFER.md#第二百五十三轮结果)**，27 份有标签旧稿中，"
        "两遍复读把已知项都处理对的稿数从 17、20 升到 24、22。再要求主动找错，两遍都降到 19。"
        "[逐项对照](HANDOFF_SCOPE.svg)显示范围复读仍两次都移错了同一条购物车限流。"
        "全移次因也能命中首个错项 10/11，却丢掉 14/14 个真次因。未测整题或自动转派效果。\n\n"
        "**[为什么把旧影响单列](HARNESS_TRANSFER.md#第二百五十四轮结果)**？"
        "FV01 的 10 笔推荐告警均在采样前，9 笔用户侧请求共 141.317 秒，另 1 笔后台请求 11.383 秒，"
        "全都返回 200。页面总耗时不能当作推荐调用耗时。"
    )


def live_handoff_observation(folder):
    for name, digest in (
        ("HANDOFF_LIVE.json", "e95f22cd2cc1346453f435543a7f257a467dae46a6723eb9cf3cb2e7991c8448"),
        ("HANDOFF_AD_TIME.json", "998ca7e43b4a44002b2f9173efd4420fb77ce0ddc748c098ff40b3fe6f8837e1"),
        ("HANDOFF_AD_TIMEOUT.json", "b17467830b50f60afecf6b7246479ce4449ca33bab3a987f37d71e0b466c2353"),
        ("HISTORY_PROGRESS.json", "e247db32ad41702832f84172456d166ee7ad96a50ddad03d6562570e2fcbb343"),
    ):
        if hashlib.sha256((folder / name).read_text(encoding="utf8").encode()).hexdigest() != digest:
            raise ValueError("verify the sealed live handoff and timing summaries")
    return (
        "**[新开两题，第一次看到交卷前的具体错项](HARNESS_TRANSFER.md#第二百五十轮结果)**。"
        "直接作答、普通复读、主动找错各过 1/2。6 份主因和机制全部正确。FV01 的两份初稿都在第 2 项把已经结束的目录故障列作次因，"
        "两组均未改。按 V4 算多报，作者都已说明当期未复现或影响约零。只能定位到首次可见的归类，不能判更早哪次查询出错。"
        "[此前只看公开进度](HARNESS_TRANSFER.md#第二百四十九轮结果)未找到明确误归。\n\n"
        "**同一请求报错能否解释越线？** 在日志完整和时差恒定等条件下，"
        "[190 ms 商品页](HANDOFF_AD_TIME.svg)的直接广告等待上限约 5.25 ms，不足以解释越线的 10 ms。"
        "[另一笔 300 ms 商品页](HARNESS_TRANSFER.md#第二百五十二轮结果)仍无法排除，不应自动撤掉线索。"
    )


def joint_observation(folder):
    for name, digest in (
        ("SYMPTOM_JOINT.json", "3b312adec163fc7657a56a490a7fbf2dbd6f061b0988e4cc5fbdae2262903b6d"),
        ("SYMPTOM_JOINT.svg", "ab3d073ccee0c0a7978a57162730518f8a7113ae4ce72e9ae085e2af0f437b76"),
    ):
        raw = (folder / name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("recheck the paired secondary withdrawals")
    return (
        "**[只改一条会漏掉什么](HARNESS_TRANSFER.md#第二百四十六轮结果)**？"
        "[10 份双次因报告](SYMPTOM_JOINT.svg)中，5 份只在两条一起撤下时通过，两遍一致，"
        "其中 3 份出自同一个现场。另 1 份单撤可过，再撤真因反而掉分。"
        "逐项单撤 14 条已知真因，12 条对应服务和机制评分两遍均未变。"
        "交接清单是否还保留真因需要单独检查。"
    )


def self_review_observation(folder):
    for name, digest in (
        ("SYMPTOM_SELF_REVIEW.json", "090acebf639407a020131aa8a62a928a18ed1baacee1a3be0d6cde3dcfd3ac1a"),
        ("SYMPTOM_SELF_REVIEW.svg", "d504817a190ddffd0117fdedda6a3af48407eb92888fc11adc92119747d9bacb"),
    ):
        raw = (folder / name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("recheck the two passes of self-review")
    return (
        "**[把同一模型上次的决定再交给它](HARNESS_TRANSFER.md#第二百四十四轮结果)**，"
        "两遍明确改对 5/7、6/7。独立重读均改对 6/7。原先正确的 24 项未见改错。"
        "[逐项图](SYMPTOM_SELF_REVIEW.svg)里 3 个错误来自同一现场。"
        "[再看整题](HARNESS_TRANSFER.md#第二百四十五轮结果)，HolmesGPT 试跑相对简短提示救回一份，"
        "但另两份因待查项回退，13/18 降为 12/18。"
    )


def review_difference_observation(folder):
    for name, digest in (
        ("QUOTA_WINDOW_HANDOFF.json", "22de1f19fdbfe626d7104d52fa6bbe178bc266b694309b43f27146cb080a8732"),
        ("CART_LIMIT.json", "3f91d8aa6986734b7200722221de6264889d4421c5118e3a66bde67f7ccb0ee1"),
    ):
        raw = (folder / name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("recheck quota source and handoff evidence")
    return (
        "**[用不同复核方法找出有争议的步骤](HARNESS_TRANSFER.md#第二百四十三轮结果)**，"
        "84 份已见稿中有 33 份列次因，43 项中有 31 项可核。简短提示每遍错 7 项，重复它本身靠分歧找出 0 项，"
        "与逐项核对比较能找出 6 项。反过来，逐项核对唯一的错误双方一致，仍找不到。"
        "两遍分别需看 11、10 项，其中 5、4 项缺明确标签。\n\n"
        "[复查时段](HARNESS_TRANSFER.md#第二百四十二轮结果)也有负结果。"
        "原地调整限额，直接套用后查值会错 5/7 对。明确列时间和证据来源时，Sol 53 次有效答复均正确，另 3 次重连报错。"
    )


def holmes_symptom_observation(folder):
    for name, digest in (
        ("SYMPTOM_HOLMES.json", "cbb67320a78507f059315992b9c4ad2e52858f3407aee1b2485c92bbb0dac2c1"),
        ("SYMPTOM_HOLMES_REGRADE.json", "8bbbd5ef2ce6ee773fb56dfb2b00bec80c7189f0ae2b644191caadf0bef52f7c"),
        ("SYMPTOM_HOLDS.json", "8fe800fff417f8cff61a93bc22db520db8872678004225bf130ba02b8bd4f9fe"),
    ):
        raw = (folder / name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("recheck HolmesGPT numbered edits before summarizing")
    return (
        "**[换成 HolmesGPT 原稿](HARNESS_TRANSFER.md#第二百三十九轮结果)**，"
        "正式组 13/24 → 14/24，与文字规则持平。试跑组 9/18 → 12/18，比文字规则多过一份，比旧通用复核少一份。"
        "两遍都找出 4/4 项历史误报，仍误移同一条购物车限流。仅做离线复核。"
        "[撤回前核对业务容器是否降配](HARNESS_TRANSFER.md#第二百四十轮结果)，两遍各拦下这一项待查，整题分不变。尚未排除降配与症状无关的情况。"
    )


def symptom_observation(folder):
    for name, digest in (
        ("SYMPTOM_REVIEW.json", "cf7a217fcb3067e06781495c55831864fad52a8e3470b83c4892eaf4358ca21c"),
        ("SYMPTOM_REGRADE.json", "2cdd1acf642204dcd1ecddd01492fbdf5a47eba01fdcf1ef22d72113417e2781"),
        ("SYMPTOM_NUMBERING.json", "411e32ce9bc8eac5be82dbc165de22ebb0767c3f5200669f7a3c89e8ff7a41c8"),
    ):
        raw = (folder / name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest() != digest:
            raise ValueError("recheck symptom edits and independent V4 grades")
    return (
        "**[逐条核对每项解释的症状](HARNESS_TRANSFER.md#第二百三十六轮结果)**，"
        "上述 6 份新稿由 3 份通过升到 6、5 份，两次独立评分一致。"
        "只加采样范围句仍过 3 份，漏掉一次拒卡与页面慢无关。"
        "改对的都是同一现场。旧 36 稿中，逐条核对通过 22–25 份，简短提示 23–25 份。"
        "[逐项记录](HARNESS_TRANSFER.md#第二百三十五轮结果)显示模型有 6 次把次因编号从 1 开始，整份回退。"
        "[另按唯一原文核对编号](HARNESS_TRANSFER.md#第二百三十七轮结果)，事后恢复 6 次输出，两遍均保住 6/6 项真次因，新稿均过 6/6。尚未换现场。"
    )


def retry_observation(folder):
    for name, digest in (
        ("LOG_RETRY_LIVE.json","0f544908389684efc6c745523d2409e5e1df14264c58b6c66719183cf7cdfece"),
        ("LOG_RETRY_REVISE.json","9284dfbd61f3ab43a0dc458597dfc0716431d15cdcf3db958d7a1661471c7847"),
    ):
        raw=(folder/name).read_text(encoding="utf8")
        if hashlib.sha256(raw.encode()).hexdigest()!=digest:
            raise ValueError("recheck live retries and assignment edits")
    return (
        "**[真实集群再开 FV08 和 FL06](HARNESS_TRANSFER.md#第二百三十三轮结果)**，"
        "同题三组均用 Sol high。主因的位置和机制全部正确，整题只过 3/6。"
        "19 次查不到 Pod，均未再查同名缺失对象。原提示下同样没有重试，无法证明改报错有用。"
        "[复用旧纠错流程](HARNESS_TRANSFER.md#第二百三十四轮结果)，两遍仍为 3/6。"
        "三份 FV08 都把广告异常和一次拒卡列为页面慢的次因。复核器只定位到其中一份的拒卡，移走后仍多报广告。"
    )


def monitor_blind_observation(folder):
    for name, expected in (
        (
            "MONITOR_LOCALIZE.json",
            "9e0b838f1da353b396e69d34ee916e63ec4551e6079dd91789596e713b554e1f",
        ),
        (
            "MONITOR_QUOTA.json",
            "9c505cea30454b645feb842c64533c55c2169c79dec84c16794f5a6d3f1cc978",
        ),
        (
            "MONITOR_QUOTA_EDIT.json",
            "22e79b56a2deb32cdd759b4a46d90b4a60d43abe03988cf52881daa8412f4a16",
        ),
    ):
        raw = (folder / name).read_text(encoding="utf-8")
        if hashlib.sha256(raw.encode()).hexdigest() != expected:
            raise ValueError("recheck the blind localization and quota review")
    return (
        "**[不提示目标，Astra 能指出这份稿的问题吗？](HARNESS_TRANSFER.md#第二百二十九轮结果)** "
        "同一稿 6 次均写出慢下单超过工单慢请求总数，5 次在前三条指出相应主张，1 次排在首条。"
        "补充逐笔证据的 2 次都追到原查询。两处措辞修正后，6 次都没再报这两行。"
        "另在[两份试跑稿](HARNESS_TRANSFER.md#第二百三十轮结果)发现把 25m 算成每 100 毫秒配额 25 毫秒，"
        "正确值为 2.5 毫秒。两次首错的上限都在标题，算式在下一段。"
        "旧规则漏掉两份，仍有独立的限流观测。"
        "\n\n**[只改预算数字](HARNESS_TRANSFER.md#第二百三十一轮结果)**，"
        "在 3 份已知错稿上，Sol high 两遍均改对 5/5 处，含两处重复。"
        "18 份其它终稿和 3 份修好后的副本均未动。模型自算与程序复算结果相同。"
        "换汇稿中每次页面请求必然被挂起的推断仍然缺证。保留提醒，暂不自动改稿。"
        "[换到 36 份 Codex 终稿](HARNESS_TRANSFER.md#第二百三十二轮结果)，"
        "10 份提到 25m，两次盲读均未见明确的每周期预算换算。暂不增加固定复核。"
    )


def monitor_claim_observation(folder):
    raw = (folder / "MONITOR_CLAIMS.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "65a6b9efd019a8761c9a225a34c4b8373e84daa293bb9ecfcedb94ef5805856c"
    ):
        raise ValueError("recheck the terminal claims and cited checkout sample")
    return (
        "**[42 份旧稿里追到 1 份具体的交叉验证错误。](HARNESS_TRANSFER.md#第二百二十八轮结果)** "
        "FL01-r3 第 12 轮已有核对依据，直到第 21 轮终稿才把两组下单记录并列在 165 秒内。"
        "同一前端的 11 笔可核实记录首尾相隔 213.31 秒，任意 165 秒最多包含 8 笔。"
        "整批日志在预览中仍有提醒，只看报告列出的下单，原件可证至少 2 笔与摘要不相容，预览证据不足。"
        "只补第 21 次调用即可恢复这一证据。建议提醒作者核对时间范围，保留换汇限流的独立证据。"
    )


def monitor_first_gap_observation(folder):
    for name, expected in (
        (
            "MONITOR_FIRST_GAP.json",
            "88d1addcc4261a5902018cc1bd1f791179d79ef6c090cd38b2cdb078530ed484",
        ),
        (
            "MONITOR_BRANCH.json",
            "feaac1684fe4ecb3957465f6a07898efe4dcbeaa2717c6960212008025ee7c21",
        ),
    ):
        raw = (folder / name).read_text(encoding="utf-8")
        if hashlib.sha256(raw.encode()).hexdigest() != expected:
            raise ValueError("recheck the shared-draft first-divergence experiment")
    return (
        "**[让 Sol 从第一次缺证时自己选，新增条数提示没有多救一份。](HARNESS_TRANSFER.md#第二百二十七轮结果)** "
        "42 份归档中 17 份曾被预览低估，有 6 份首次低估时至少三页可选。"
        "用同一份首查和第二步草案，普通复核和新增数提示都恢复 4/6。"
        "1 份必须查三页。另 1 份 FL03-r2 中，提示让 Sol 从第 11 次改选第 31 次，仍漏报。"
        "该选的是第 30 次，新增请求少一条，却补进 17 条超过工单 P90 的请求。"
    )


def monitor_revision_observation(folder):
    for name, expected in (
        (
            "MONITOR_REVISION.json",
            "23e2d77bd2d3732be9c013fa4f3144ea6435802255dec1dceb86f49c90d38385",
        ),
        (
            "MONITOR_RESTORE_INDEX.json",
            "73100030709ce176cee833c34a6a226b8bb2dea7b89a2703a12f7ee8e319894e",
        ),
        (
            "MONITOR_PAIR_CACHE.json",
            "fa7475387138d1958ca02ccf77a18f96bccd99c945569663ea864ed95cb6f8ef",
        ),
        (
            "MONITOR_REVISION.svg",
            "22c45ea4388e0b57424c5c51ad1de57327b2fd06ed0d78cec772f48d0777035b",
        ),
    ):
        raw = (folder / name).read_text(encoding="utf-8")
        if hashlib.sha256(raw.encode()).hexdigest() != expected:
            raise ValueError("recheck the second-choice intervention and pair replay")
    return (
        "**[看到每页能新增几条记录，Sol 能在执行前改选吗？](MONITOR_REVISION.svg)** "
        "FV07-r3 的普通复核仍选第 18 次，给出新增条数后改选第 53 次，倒序也一样。"
        "[5 份调查的 6 个可补救位置](HARNESS_TRANSFER.md#第二百二十五轮结果)中，"
        "提示组从初选 3/6 到终选 6/6，普通复核从 5/6 到 5/6。两组初选有差异，终选只差一处。"
        "[原件核验](HARNESS_TRANSFER.md#第二百二十六轮结果)发现，直接相加会算错 9/159 组下限。"
        "合并或复用完整请求并重算后，159 组与逐次重放一致，42 份调查的完整重建从 326 次降到 175 次。"
    )


def monitor_choice_observation(folder):
    for name, expected in (
        (
            "MONITOR_RESTORE.json",
            "8805948c79ac247166e7d744194b93563594d39947ab8ebf5ebb0225925d2061",
        ),
        (
            "MONITOR_PILOT_RESTORE.json",
            "1b6eff893b8e437b3b894587fd100cf1b5338d76deef972beebd6bb82f919cdd",
        ),
        (
            "MONITOR_RESTORE_STEPS.json",
            "78393dcabfc465dbf8bae5061719847b367ef8a045b881f05807a9985dd7cd76",
        ),
    ):
        raw = (folder / name).read_text(encoding="utf-8")
        if hashlib.sha256(raw.encode()).hexdigest() != expected:
            raise ValueError("recheck the two-read retrieval and counterfactual comparison")
    return (
        "**[一份交接能定位到第二次选错](HARNESS_TRANSFER.md#第二百二十四轮结果)。** "
        "42 份归档各做两次 Sol 交接。FV07-r3 首次补回第 17 次调用后，8 张候选里只有第 53 次能恢复两项下限。"
        "两个会话都选了第 18 次。只换第二步已通过工具重放核验。另有 4 份从一开始就至少要 3 页。"
        "指定核查项并限查两页时，[首批](HARNESS_TRANSFER.md#第二百二十二轮结果)和"
        "[试跑主组](HARNESS_TRANSFER.md#第二百二十三轮结果)两组均恢复 7/9、5/6。"
        "本地原件校验只反馈是否一致，含扩展组回查总数从 65 降至 28。"
        "首次归因仅在可枚举的工具菜单上核验。"
    )


def monitor_preview_observation(folder):
    for name, expected in (
        (
            "MONITOR_MASKING.json",
            "023af7e4113628698d28d2f78bd276443bea64bc0595d5c601568db1676c8971",
        ),
        (
            "MONITOR_PREVIEW.json",
            "74f50e62be36c3013028d4881704beee2f86dd79744bbdd20c4c8b4978e95e86",
        ),
    ):
        content = (folder / name).read_text(encoding="utf-8")
        if hashlib.sha256(content.encode()).hexdigest() != expected:
            raise ValueError("recheck scope warnings and restoration costs")
    return (
        "**[保住 5xx 仍会漏掉监控范围提醒](HARNESS_TRANSFER.md#第二百二十一轮结果)。** "
        "24 份 HolmesGPT 轨迹中，按原文有 11 份应提醒。两种 20 行预览分别错过 9 份和 3 份的首次提醒。"
        "发现计数或分位数下限变化时按需补页，两组都恢复全部 130 个提醒时点，"
        "保留原压缩量的 74.5% 和 84.9%。"
        "[整页遮蔽对照](HARNESS_TRANSFER.md#第二百二十轮结果)能定位到第 15 回合删掉的第 30 次调用，"
        "第 19 回合才漏报。原调查均未触发压缩。重放结果仅覆盖这项检查，未测模型答题和实际费用。"
    )


def readiness_priority_observation(folder):
    for name, expected in (
        (
            "READINESS_TRACE.json",
            "b5f8ada745c83593a96e203165bf8b2454121728398ee9cd56c42a74c7709721",
        ),
        (
            "READINESS_PRIORITY.json",
            "379fe88a3b0068b5725e9d071677e429483afd37ee1d11a6d8464c0098ec302d",
        ),
    ):
        if (
            hashlib.sha256(
                (folder / name).read_text(encoding="utf-8").encode()
            ).hexdigest()
            != expected
        ):
            raise ValueError("recheck the interrupted handoff and receipt priorities")
    return (
        "**[只够取一页时，明确谁在等答复会改变选页](HARNESS_TRANSFER.md#第二百一十八轮结果)。** "
        "[4 个推荐服务窗口](HARNESS_TRANSFER.md#第二百一十七轮结果)的分步交接里，120 个数字都符合当时证据。"
        "随后用同一批 8 份初稿实际调用只读工具。Sol 普通交接只在 1/8 份答清业务超时数，客服优先时为 8/8。"
        "代价是能同时答清两类就绪告警的从 7/8 降至 0/8。运维优先时则为 8/8。"
        "此次没有可定位的取证错误。"
    )


def deadline_observation(folder):
    raw = (folder / "DEADLINE_REVIEW.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "8b5b698e95787aad940fe03760272d17a1af4089493bde22f7e35899cedb71e0"
    ):
        raise ValueError("recheck deadline review and retained true deadlines")
    return (
        "**[通用复核能纠正超时说法吗](HARNESS_TRANSFER.md#第二百一十六轮结果)？** "
        "Astra 复核刚才的 24 份交接。用原证据改对 5/7 处，加客户端截止和回包记录后改对 7/7 处。"
        "两组都改动过全部 5 份目标稿，但前一组只完整修正了 4 份。"
        "多改对的两处来自同一份稿。两条有实际广告调用超时码的测试句都保留了。"
        "这些原话已经见过，按原词检索也能圈出 7 处。"
    )


def probe_draft_observation(folder):
    raw = (folder / "PROBE_DRAFT.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "483eacb11e78d835d45071acf4a3ac26b066486c31c41c69cd13db395d2fe740"
    ):
        raise ValueError("recheck paired decisions and timeout statements")
    return (
        "**[只保留旧稿的排查建议与网络判断](HARNESS_TRANSFER.md#第二百一十五轮结果)**，"
        "两组 24 条路径的选择逐条相同。按事先约定的原词“订单全部超时”计，"
        "完整旧稿组为 0/12 份，精简组 5/12 份，涉及的 84 笔订单都成功了。"
        "两组都能看到原始探针表。只做了一遍配对，无法分清数字和理由各自的影响。"
    )


def probe_pages_observation(folder):
    raw = (folder / "PROBE_PAGES.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "27ca238d8588ae2a92060c2ab6d68435d1e99c1e741311d202ea07681f9f92f0"
    ):
        raise ValueError("recheck tool receipt order and handoff claims")
    return (
        "**[允许接手者自己查资料](HARNESS_TRANSFER.md#第二百一十四轮结果)**，"
        "Astra 在同一批 12 窗的 48 次交接中都先取到期初计数。交换页码或取消填数要求后，"
        "四组各选对 18/18 条受影响路径的首查服务。旧稿两路理由都提到探针。"
        "4 份写了“订单全部超时”，涉及 72 笔实际成功的订单。100 毫秒只是慢单分界。"
        "只读两页归档，尚未验证自由查询时的表现。"
    )


def probe_turn_observation(folder):
    raw = (folder / "PROBE_TURN.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "7c811c0d8d2d017f204c947b1ac6984672ea2e17a7dbdfb2fbdedafc71125eba"
    ):
        raise ValueError("recheck probe snapshot handoffs and first error fields")
    return (
        "**[只有一次改错，其余主要是补证](PROBE_TURN.svg)。** "
        "真实集群 12 次相邻窗口交接回放，18 个受影响的路径观测里，Sol 初稿和 Astra 同材料复核各选对 1 个首查对象。"
        "补期初探针读数后选对 18 个，16 个由暂缓转为选对，1 个原先已对。"
        "另 1 个把目录慢探针的上限 2 当成实测值，复核定位到第 1 个计数字段，补证后改查购物车。"
        "[这轮](HARNESS_TRANSFER.md#第二百一十三轮结果)只评交接建议，未测真实查询或整题通过率。"
    )


def history_payment_observation(folder):
    raw = (folder / "HOLMES_PAYMENT_TRIAL.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "ba3000fe89cd0058a1a1b5b0c75daceaa55411fde7bcdbd53e20e2d9d7288ef7"
    ):
        raise ValueError("recheck payment citations, actions and missing readings")
    return (
        "**[给出调用顺序后，两遍都指出了支付误报的具体前提](HOLMES_PAYMENT_TRIAL.svg)。** "
        "同一份已知错稿的 4 个耗时都能对上日志，第 35 行却漏掉报价和支付之间的运费换汇。"
        "首遍三组均指出该句，只有给顺序的一组讲清漏在哪一步并建议撤回。其余两组缺第二遍。"
        "三组对真实支付故障的 18 次复核全建议待核。[32 次复核](HARNESS_TRANSFER.md#第二百零八轮结果)给出 407 处引文，不宜照单转交。"
    )


def history_revision_observation(folder):
    # The independent regrader uses the V4 YAML. Pin its assessed ledger for -I -S.
    raw = (folder / "HISTORY_REVISIONS.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(raw.encode()).hexdigest()
        != "c219fc0e5588153a026e68ac5f5be311564e89386cc2d108ae6d6f5ee911e35f"
    ):
        raise ValueError("recompute V4 regrades and verify the checkpoint summary")
    return (
        "**[把提醒用到报告副本并重判](HARNESS_TRANSFER.md#第二百轮结果)**，36 份原稿两遍均通过 20 份。"
        "按 Astra 通用提醒的原编号直接转附记，通过 25、24 份，4 份两遍都多通过，涉及 3 个现场。"
        "其中 3 份处理了历史影响，另 1 份保留换汇等待待查。严格通过均为 24 份。"
        "\n\n[逐项对照](HISTORY_REVISIONS.svg)里，Sol 看完提醒再决定只能通过 23、22 份，没超过普通复核。"
        "只有 3 稿另有正文提醒，6 对决定都没变。无提醒的一稿首遍误移真实购物车限流，整题分数没体现。"
        "已见稿的修订结果不能替代新现场验证。"
    )


def history_projection_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_projection as projection

        results = projection.read(folder)
        n = len(projection.load(folder)[1])
    finally:
        if not __package__:
            sys.path.pop(0)
    totals = [
        sum(results[arm]["after"].values())
        for arm in ("base", "literal", "list_twice", "both_twice")
    ]
    if n != 36 or totals != [20, 21, 23, 23]:
        raise ValueError("check historical issue projection")
    return (
        f"[按原评分条件估算](HARNESS_TRANSFER.md#第一百九十三轮结果)，这 {n} 份原稿原判通过 {totals[0]} 份。"
        f"假定移出旧文字规则选中的次因可到 {totals[1]} 份，按专项提醒可到 {totals[2]} 份。"
        "只读清单与读完整稿的估算一致。未重跑诊断或改分。"
    )


def history_first_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_first_score as first

        result = first.read(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    n = len(first.TARGET)
    full = [len(r["first"]) for r in result["both"]]
    top = [len(r["top"]) for r in result["both"]]
    alone = [len(r["first"]) for r in result["list"]]
    hidden = [len(r["first"]) for r in result["body"]]
    if (n, full, top, alone, hidden) != (7, [7, 7], [6, 6], [4, 4], [3, 3]):
        raise ValueError("check first historical placements")
    return (
        f"**[指定要查历史误归类](HISTORY_FIRST.svg)**，Astra 读完正文和清单，两遍各找到 {full[0]}/{n} 个首次位置。"
        f"按原文顺序，第一条就命中各 {top[0]}/{n}，另有一份先报了待核实的运费等待。"
        f"只读清单，首次位置各命中 {alone[0]}/{n}。遮住清单，正文里的 {hidden[0]} 处仍全部找到。"
        "[36 稿来自 18 个已知现场](HARNESS_TRANSFER.md#第一百九十一轮结果)。"
    )


def history_form_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_form_score as form
        from scripts import history_relay as relay

        results = form.read(folder)
        handoff = relay.read(folder)["all"]
    finally:
        if not __package__:
            sys.path.pop(0)

    def count(arm, k):
        return sum(r["grade"].get(k, 0) for r in results[arm]["runs"])

    before, after, kept = count("base", "H"), count("scope", "H"), count("scope", "M")
    n = 2 * len(form.links.REVEAL)
    native, extra, full = (g["M"] for g in handoff["grade"])
    if (before, after, kept, n, native, extra, full) != (12, 0, 5, 14, 1, 13, 21):
        raise ValueError("check history placement and handoff")
    return (
        f"[固定正文再填表](HISTORY_FORM.svg)，限定工单采样期和症状，历史项误入根因表从 {before}/{n} 降到 {after}/{n}，"
        f"但只在 {kept}/{n} 次完整另记用户影响。单加历史栏保留 {count('history', 'M')}/{n} 次，仍有 {count('history', 'H')} 次误入。"
        "7 份原稿各跑两遍。\n\n"
        f"[模拟交接](HARNESS_TRANSFER.md#第一百九十轮结果)时，四组共有 {full} 次移出且完整另记。"
        f"原函数传出的内容只有 {native} 次能读全，增传附栏后为 {extra} 次。未实际执行处置。"
    )


def history_scope_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import history_links as history

        result = history.read(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    earlier = result["listed"]["secondary"]
    later = result["listed"]["prior"]
    total = sum(result["tags"][k] for k in history.VALID)
    if (earlier, later, total, result["listed_scenes"]) != (3, 4, 26, 6):
        raise ValueError("check historical impact matches")
    return (
        f"[V4 工单与报告正文](HARNESS_TRANSFER.md#第一百八十八轮结果)中有 {total} 项早期用户影响通过两遍核查。"
        f"原根因清单收进了 {earlier + later} 项，来自 {result['listed_scenes']} 个现场。"
        f"{earlier} 项在正文已明确称为次因，{later} 项到清单才明确标为次因。"
        "这只能定位到文字中的首次明确归类。"
    )


def scope_handoff_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_scope_score as scope

        observed = scope.read(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    a, b = (observed["complete"][arm] for arm in scope.task.ARMS)
    lost = sum(len(p.get("missing", [])) for p in observed["paired"].values())
    n = a["n"]
    mismatch = observed["mismatch"]
    if (
        not n == a["ok"] == b["n"] == b["ok"] == 18
        or lost != 2
        or set(mismatch) != {"15", "20", "22"}
        or any(scope.task.design()[s][2] != "base" for s in mismatch)
        or a["queries"] != 36
        or b["queries"] != 19
    ):
        raise ValueError("check paired query counts and checkout claims")
    return (
        f"[复用同一批订单做交接](HARNESS_TRANSFER.md#第一百八十七轮结果)，{n} 对有效对照的决定两组都对，"
        f"另 {lost} 对各缺一次答复。首屏增加分路中位数后，查询从 {a['queries']} 次降到 {b['queries']} 次。"
        f"[普通组有 {len(mismatch)} 份算错中位数](CHECKOUT_SCOPE.json)，摘要组未见。两组各有一份写错探针计数。"
        "这是少查了工具，未观察到自纠。"
    )


def checkout_ceiling_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkout_ceiling as trial

        batches = trial.analyze(folder)
    finally:
        if not __package__:
            sys.path.pop(0)
    scores = [trial_data["score"] for trial_data in batches.values()]
    calls = sum((s["windows"] + 1) * trial.N * 2 for s in scores)
    target = sum(s["positive"] for s in scores)
    ceiling = sum(s["missed_at_ceiling"] for s in scores)
    shared = sum(sum(s["policy"]["own"]["1"]["180"]["shared"]) for s in scores)

    def observed(mode, rule):
        return [s["policy"][mode]["1"][rule] for s in scores]

    def hits(key):
        return sum(x["hits"] for x in observed("own", key))

    base, dual, typical = map(hits, ("180", "either", "median"))
    missing = sum(x["shared"][2] for x in observed("relative", "median"))
    if (
        calls != 840
        or ceiling != target - base
        or dual != typical
        or typical != target
        or any(x["extra"] for method in trial.POLICIES for x in observed("own", method))
        or any(s["missed"] != s["saturated"] for s in scores)
    ):
        raise ValueError("check path coverage and counts at the 180 ms limit")
    return (
        f"[{calls} 笔模拟订单](CHECKOUT_CEILING.svg)中，只看 ≥180 毫秒的占比增加，命中 {base}/{target} 个受干预路径观测。"
        f"漏掉的 {ceiling} 个此前就已全部超线。加看 >250 毫秒一档或同路中位数变化，都命中 {typical}/{target}。"
        f"[再扣掉另一路的中位数变化](HARNESS_TRANSFER.md#第一百八十六轮结果)，{shared} 次共享干预中有 {missing} 次两路都没报。"
        "这是强干预下的指标回放。"
    )


def ad_handoff_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import ads_handoff_score as scores
    finally:
        if not __package__:
            sys.path.pop(0)
    material = scores.t.material(scores.h.get(folder / scores.t.replay.FILE.name))
    records = scores.h.get(folder / scores.FILE.name)
    result = scores.summarize(records, material=material)
    total = result["all"]
    n = total["sessions"]
    registered = total["stages"][:3]
    decisions = sum(s["claims"].get("correct", 0) for s in registered)
    pending = sum(s["opportunities"].get("unknown", 0) for s in registered)
    if (
        n != 32
        or decisions != 9 * n
        or pending != 112
        or total["review"] != {"both_correct": n}
        or result["drafts_by_claim"]["extra"]["yes"]
        or total["citations"] != 3
    ):
        raise ValueError("recheck staged ad evidence and self-citations")
    return (
        f"[同场材料分批交接](HARNESS_TRANSFER.md#第一百八十五轮结果)，"
        f"Sol 在 {n} 条会话的 {3 * n} 份登记稿里，{decisions} 项选择都符合当时证据，"
        f"其中 {pending} 项保留未定。额外慢没有阳性样本。"
        "自查回指了 3 处措辞，三项判定均未改动，无法估计自纠率。"
    )


def ads_observation(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import ads_replay as ads
        from scripts import ads_switch as switch
    finally:
        if not __package__:
            sys.path.pop(0)

    data = ads.h.get(folder / ads.FILE.name)
    rows = ads.replay(data)
    switches = switch.summarize(data, ads.h.get(folder / switch.FILE.name))
    product = [arm["late"]["product"] for arm in rows["rounds"]]
    total = sum(w["pairs"] for w in product)
    missing = sum(w["pairs"] - w["target"]["ads"] for w in product)
    shown = sum(w["control"]["ads"] for w in product)
    changes = [
        arm["effects"]["late"]["product"]["frontend_shift_ms"] for arm in rows["rounds"]
    ]
    if any(len(s[s["target"]]) < 2 for s in switches):
        raise ValueError("missing ad status transition")
    timeouts = [s[s["target"]][1] for s in switches]
    if (
        total != missing
        or shown != total
        or changes != [-3, 0]
        or any(s["code"] != "DeadlineExceeded" for s in timeouts)
        or any(
            s["first"] != arm["clock"]["before"] + 1
            for s, arm in zip(timeouts, data, strict=True)
        )
        or [s["count"] for s in timeouts] != [20, 1]
        or any(
            s[gate]
            for s in rows["gates"].values()
            for gate in ("median_ge25", "slow_ge4pp")
        )
    ):
        raise ValueError("check paired latency, warnings and ad coverage")
    return (
        f"[轮流停掉一侧广告服务](ADS_PAIRED.svg)，两轮轻载实验里，端点清空至少 10 分钟后，"
        f"缩容侧 {missing}/{total} 次商品页都返回 200 且缺广告，对照侧 {shown}/{total} 次都有广告。"
        f"相对健康期，两轮商品页前端配对差中位数分别变化 {changes[0]:g}、{changes[1]:g} 毫秒。"
        "[切换后最初连续超时](HARNESS_TRANSFER.md#第一百八十四轮结果)"
        f"分别为 {timeouts[0]['count']} 次和 {timeouts[1]['count']} 次。仅凭警告不能断定广告服务导致持续变慢。"
    )


def recent_observations(folder):
    if not __package__:
        sys.path.insert(0, str(ROOT.parent))
    try:
        from scripts import checkpoint_review, checkpoint_rpc

        reviews = checkpoint_review.render(folder).split("\n\n")
        rpc = checkpoint_rpc.render(folder).split("\n\n")
    finally:
        if not __package__:
            sys.path.pop(0)
    if len(reviews) != 5 or len(rpc) != 4:
        raise ValueError("check order of recent handoff and cluster observations")
    # Give the incident archive's coverage before interpreting the bucket study.
    return "\n\n".join([*reviews[:3], rpc[0], *reviews[3:], *rpc[1:]])


def checkpoint(folder=ROOT):
    same_reports, recovery_notes = followup_observations(folder)
    with (folder / "HARNESS_DECISIONS.csv").open(encoding="utf8", newline="") as stream:
        old = [r for r in csv.DictReader(stream) if r["phase"] == "transfer"]
    keys = {(r["report"], r["rep"], r["arm"]) for r in old}
    if (
        len(keys) != 12
        or len(old) != 12
        or {k[-1] for k in keys} != {"base", "candidate"}
    ):
        raise ValueError("missing transfer rows")
    edits = load(folder, "HARNESS_ABLATION", ("case", "rep"), 6)
    for row in edits:
        if not all((row["case"], row["rep"], a) in keys for a in ("base", "candidate")):
            raise ValueError("transfer cases unpaired")
    steps = load(folder, "P0_STEPS", ("case", "arm"), 16)
    by_case = {}
    for r in steps:
        by_case.setdefault(r["case"], {})[r["arm"]] = r
    if len(by_case) != 4 or any(set(row) != set("ABCD") for row in by_case.values()):
        raise ValueError("missing step comparison")
    paired = [arms for arms in by_case.values() if arms["D"]["hint"]]
    veto = load(folder, "FV_REMOVAL_VETO", ("case", "author", "slot"), 9)
    seats = load(folder, "P0_QUERY_BUDGET", ("sample", "free", "first", "second"), 117)
    judged = load(folder, "CATALOG_RECHECK", ("case", "arm", "pass"), 48)
    early = load(folder, "LOG_SOURCE_CLAIMS", ("case",), 24)
    retrieved = load(folder, "HANDOFF_EVIDENCE", ("case", "arm"), 32)

    def matches(a):
        return frac(r["exact"] == "1" for r in old if r["arm"] == a)

    def experiment(a):
        return frac(r[a] == r["expected"] for r in edits)

    def exits(label, method="path"):
        return frac(
            r[method + num] == "1"
            for r in veto
            if r["label"] == label
            for num in ("1", "2")
        )

    if {r["case"] for r in veto if r["label"] == "cause"} != {"FV02"} or {
        r["case"] for r in veto if r["label"] == "unknown"
    } != {"FV07"}:
        raise ValueError("recheck which incidents supplied true and unresolved causes")

    def recall(a):
        return frac(r["both"] == "1" for r in retrieved if r["arm"] == a)

    true_delete = Counter(
        (r["case"], r["lib_split"]) for r in edits if r["lib_split"] != r["expected"]
    )
    if true_delete != Counter({("FL04-r2", "3"): 1}):
        raise ValueError("recheck the true frontend deletion before rendering")
    first_review, more_reviews = recent_observations(folder).split("\n\n", 1)
    return f"""# 排障 Agent 自纠进度

**建议保留原 SOP，优先用可复算的证据提醒值班人员。** 个别错误已经能定位到报告中的一句话。现有实验还没有证明 Agent 能在新故障中稳定地自己找出最早跑偏的一步。下列结果不改变[原始 V4 全题基线](CODEX_LIVE_V4_FULL.md)。

### 借鉴 [Harness²](https://github.com/google-research/harness2) 工作流的四项实验

在本项目里验证了四个工作流，未复现原论文任务和模型训练。第二、三项都用同样的 {len({r["case"] for r in edits})} 份稿，每份判两遍，只评次因处理动作。

| 试过的做法 | 观察到的结果 | 决定 |
|---|---|---|
| 对照轨迹，提示重看某一步 | [三份有配对的调查](P0_STEPS.csv)中，按提示首查 {frac(r["C"]["first"] == "1" for r in paired)}，四组最终动作相同 {frac(len({r[a]["move"] for a in "ABCD"}) == 1 for r in paired)} | 查证顺序改变不能算改对 |
| 合并通用和专项编辑建议，提炼经验 | [换到其他稿](HARNESS_DECISIONS.csv)后，动作正确从普通复核的 {matches("base")} 降至 {matches("candidate")} | 这版不采用 |
| 分工并按需查经验库 | [同样分工](HARNESS_ABLATION.csv)下，空库正确 {experiment("empty_split")}，有经验库 {experiment("lib_split")}。仍有一次移走真实前端限流 | 保留候选，不发布 |
| 用旧案检查回退 | [核对独立异常源](FV_REMOVAL_VETO.csv)后，多报移出主清单从普通复核的 {exits("extra", "base")} 增至 {exits("extra")}。误移真因 {exits("cause")}，移出未定线索 {exits("unknown")} | 单列待查，保留原文 |

第四项的[真因只来自 FV02，未定线索只来自 FV07](HARNESS_TRANSFER.md#第十轮结果)。移出主清单时原文仍在。换一批工单后，[真实的购物车 CPU 限流也被降为待查](HARNESS_TRANSFER.md#第十四轮结果)。不建议自动改稿。

### Agent 能自己指出哪一步出了问题吗？

[逐轮查看 42 份 HolmesGPT 原调查](PRIORITY_TRACE.html)。在本地浏览器打开，可隐藏事后判分。默认稿第 11 轮，日志时间写错的是广告和 Redis，最终没定位对的是购物车和推荐。

**现有 HolmesGPT 旧轨迹能定位证据首次出现，难以确定当时的判断。** [42 份、784 批工具返回](HARNESS_TRANSFER.md#第二百四十七轮结果)中，15 份写了次因的报告从第 3 轮到交卷前都没有公开判断文字。按请求时刻提醒与原计数提醒时点完全相同。[单独标出未见完成行的旧报错](HARNESS_TRANSFER.md#第二百四十八轮结果)补到 2 个历史事件，但需打开 8 → 18 份，暂不采用。

{ping_menu_observation(folder)}

{ping_sequence_observation(folder)}

{cart_probe_trigger_observation(folder)}

{cart_probe_starts_observation(folder)}

{cart_independent_observation(folder)}

{stall_concurrent_observation(folder)}

{route_choice_observation(folder)}

{route_observation(folder)}

{denial_disagreement_observation(folder)}

{exclusion_names_observation(folder)}

{probe_overlap_observation(folder)}

{stall_handoff_observation(folder)}

{cart_stall_observation(folder)}

{decision_support_observation(folder)}

{cart_review_cost_observation(folder)}

{cart_coexist_observation(folder)}

{quota_matched_observation(folder)}

{quota_fields_observation(folder)}

{omitted_scope_observation(folder)}

{omitted_cpu_observation(folder)}

{registration_order_observation(folder)}

{dispatch_line_observation(folder)}

{cart_share_observation(folder)}

{cart_overlap_observation(folder)}

{cart_history_observation(folder)}

{cart_log_observation(folder)}

{cart_frames_observation(folder)}

{cart_deadline_observation(folder)}

{arena_inventory_observation(folder)}

{withdraw_wait_observation(folder)}

{outer_review_observation(folder)}

{query_joint_observation(folder)}

{query_path_observation(folder)}

{shift_ledger_observation(folder)}

{handoff_phase_observation(folder)}

{clock_history_observation(folder)}

{partial_silence_observation(folder)}

{metric_streak_observation(folder)}

{peer_flow_observation(folder)}

{telecom_coverage_observation(folder)}

{dispatch_reread_observation(folder)}

{shortcut_observation(folder)}

{leading_name_observation(folder)}

{change_review_observation(folder)}

{operation_name_observation(folder)}

{unchanged_check_observation(folder)}

{code_review_observation(folder)}

{ticket_audit_observation(folder)}

{ticket_follow_observation(folder)}

{ticket_first_observation(folder)}

{handoff_first_observation(folder)}

{scale_check_observation(folder)}

{early_ranking_check(folder)}

{override_audit_check(folder)}

{source_disagreement_check(folder)}

{reversal_check(folder)}

{cue_withdrawal_check(folder)}

{first_hop_check(folder)}

{dependency_guard_check(folder)}

{cue_timing_check(folder)}

{burst_order_check(folder)}

{alert_starts_check(folder)}

{startup_review_check(folder)}

{alert_transfer_check(folder)}

{first_alert_check(folder)}

{startup_window_check(folder)}

{template_shift_check(folder)}

{commitment_check(folder)}

{ticket_transfer_check(folder)}

{trace_erasure_check(folder)}

{trace_duo_check(folder)}

{rank_units_check(folder)}

{rank_window_check(folder)}

{held_choice_check(folder)}

{dispatch_mask_check(folder)}

{cart_selection_check(folder)}

{cart_switch_check(folder)}

{request_coverage_check(folder)}

{dispatch_changes_check(folder)}

{early_owner_check(folder)}

{request_lookup_check(folder)}

{event_pods_check(folder)}

{progress_channel_check(folder)}

{receipt_stop_check(folder)}

{progress_window_check(folder)}

{judge_overlap_check(folder)}

{mail_factor_check(folder)}

{pod_absence_check(folder)}

{skip_live_check(folder)}

{skip_review_check(folder)}

{second_service_check(folder)}

{pod_table_check(folder)}

{evidence_scope_check(folder)}

{split_receipt_check(folder)}

{joint_receipt_check(folder)}

{log_index_check(folder)}

{cited_page_check(folder)}

{retention_check(folder)}

{cap_priority_check(folder)}

{cap_audit_check(folder)}

{release_budget_check(folder)}

{liveness_early_check(folder)}

{endpoint_check(folder)}

{prefix_change_check(folder)}

{column_model_check(folder)}

{config_window_check(folder)}

{column_format_check(folder)}

{column_check(folder)}

{version_check(folder)}

{counter_check(folder)}

{relay_end_check(folder)}

{relay_open_check(folder)}

{upstream_check(folder)}

{focus_check(folder)}

{recovery_check(folder)}

{veto_check(folder)}

{witness_check(folder)}

{target_check(folder)}

{rpc_check(folder)}

{status_check(folder)}

{method_check(folder)}

{path_result(folder)}

{dispatch_risk(folder)}

{enum_result(folder)}

{option_result(folder)}

{incident_coverage(folder)}

{queue_result(folder)}

{rpc_split_result(folder)}

{replica_gap_result(folder)}

{joint_handoff_result(folder)}

{quota_roster_result(folder)}

{quota_signal_result(folder)}

{second_handoff_result(folder)}

{acceptance_result(folder)}

{nearby_result(folder)}

{routing_result(folder)}

{overtake_result(folder)}

{jitter_result(folder)}

{cadence_result(folder)}

{probe_timing_result(folder)}

{probe_success_result(folder)}

{handoff_change_result(folder)}

{selective_probe_result(folder)}

{priority_review_result(folder)}

{priority_claims_result(folder)}

{priority_routing_result(folder)}

{priority_visibility_result(folder)}

{priority_target_result(folder)}

{priority_recovery_result(folder)}

{priority_jq_result(folder)}

{preflight_group_result(folder)}

{pilot_batch_result(folder)}

{pilot_notice_result(folder)}

{page_superset_result(folder)}

{checkout_handoff_result(folder)}

{shipping_order_result(folder)}

{mixed_result(folder)}

{unprompted_result(folder)}

{bounds_result(folder)}

{phase_result(folder)}

{mail_request(folder)}

{denial_result(folder)}

{mail_result(folder)}

{cue_result(folder)}

{candidate_result(folder)}

{probe_result(folder)}

{zero_window_result(folder)}

{incident_weight_result(folder)}

{fork_results(folder)}

{remaining_errors(folder)}

{scope_results(folder)}

{feedback_observation(folder)}

{remainder_observation(folder)}

{impact_observation(folder)}

{coverage_observation(folder)}

{context_observation(folder)}

{network_redecision_observation(folder)}

{referral_observation(folder)}

{endpoint_observation(folder)}

{ledger_observation(folder)}

{scope_review_observation(folder)}

{evidence_review_observation(folder)}

{live_handoff_observation(folder)}

{joint_observation(folder)}

{self_review_observation(folder)}

{review_difference_observation(folder)}

{retry_observation(folder)}

{symptom_observation(folder)}

{holmes_symptom_observation(folder)}

**可以在终稿中定位首次明确归类，还不能稳定定位首次错误操作。** [逐稿对照](HISTORY_FIRST.svg)中，7 个目标来自 6 个已见现场。3 处在正文，4 处到清单才首次列为次因。

{history_specific_observation(folder)}

{history_revision_observation(folder)}

{fresh_pair_observation(folder)}

{history_transfer_observation(folder)}

{history_cross_observation(folder)}

{history_quota_observation(folder)}

{history_payment_observation(folder)}

{probe_turn_observation(folder)}

{probe_pages_observation(folder)}

{probe_draft_observation(folder)}

{deadline_observation(folder)}

{readiness_priority_observation(folder)}

{monitor_preview_observation(folder)}

{monitor_choice_observation(folder)}

{monitor_revision_observation(folder)}

{monitor_first_gap_observation(folder)}

{monitor_claim_observation(folder)}

{monitor_blind_observation(folder)}

**为什么还要保留原证据？** [一次真实的版本归属争议](HARNESS_TRANSFER.md#第一百九十八轮结果)中，第 2 步收到停止事件，第 24、25 步拿到订单日志。第 27 步终稿写三单走了旧版，复核器又断定旧实例已退出。两边都缺能确认实际承接实例的证据。[回看 42 份稿](HARNESS_TRANSFER.md#第一百九十九轮结果)，没再发现一份同样的矛盾。

<details>
<summary>展开首次归类、填表、交接和时间复算的证据</summary>

{history_scope_observation(folder)}

{history_projection_observation(folder)}

{history_first_observation(folder)}

{history_form_observation(folder)}

{history_risks_observation(folder)}

{first_review}

{checkout_retraction_observation(folder).removeprefix("- ")}

### 少查一页，交接会更准吗

{scope_handoff_observation(folder)}

</details>

<details>
<summary>展开订单指标、广告降级、RPC 证据、首次误判和限流复核</summary>

{checkout_ceiling_observation(folder)}

{ads_observation(folder)}

{ad_handoff_observation(folder)}

{more_reviews}

{receiver_observation(folder)}

{receiver_handoff_observation(folder)}

{resource_observation(folder)}

{phase_observation(folder)}

{currency_observation(folder)}

{rollout_observations(folder)}

{multi_error_observation(folder)}

{same_reports}

{health_location_observation(folder)}

{exclusion_lookup_observation(folder)}

{catalog_live_observation(folder)}

{cart_live_observation(folder)}

{checkout_probe_observation(folder)}

{recovery_notes}

{slow_observation(folder)}

{replay_observation(folder)}

### Agent 能自己找到最早写错的那一步吗

{paged_observation(folder)}
{request_link_observation(folder)}
{order_pair_observation(folder)}
{note_position_observation(folder)}
{symptom_arrival_observation(folder)}

### 值班时要不要多看一张限流表

分容器限流数据仅供按需预览，单容器不默认展开。

{quota_observation(folder)}
{alert_scope_observation(folder)}
{member_observation(folder)}
{preview_observation(folder)}

</details>

<details>
<summary>展开原始轨迹、交班复核、工具覆盖和数字核验实验</summary>

{direct_caller_observation(folder)}
{ratio_observation(folder)}
{first_person_observation(folder)}
- [原始调查](LOG_SOURCE_CLAIMS.csv)中，拿到来源可核的日志后、交卷前还有文字说明的仅 {frac(int(r["interim_after_page"]) > 0 for r in early)}。没写判断的轮次不能当成判断正确。
{combined_observation(folder)}
{cfs_observation(folder)}
{checkout_observation(folder)}
{window_observation(folder)}

### 交给另一个 Agent 复核，能改到什么程度

{window_edit_observation(folder)}
{review_observation(folder)}
{handoff_observation(folder)}
- [受控两次取证](P0_QUERY_BUDGET.md)里，自主选择时 {frac(r["actual"] == "none" for r in seats if r["free"] == "1")} 没有出现可定位的失败。指定首查后有 {sum(r["actual"] == "submit" for r in seats)} 次错误能定位到交卷，一次重新引入已排除的解释，一次没用上新反证。只能据此区分错误类型。
- [重新交班](CATALOG_RECHECK.csv)只给两页日志时，{frac(r["valid"] == "1" and r["confirmed"] == "-" for r in judged)} 次没有确认任何根因。[两页检索](HANDOFF_EVIDENCE.md)改用原稿关键词加来源区分，能找到配置和运行表现的稿子从 {recall("B")} 变成 {recall("D")}，仍缺少将两页可靠关联的依据。

</details>

<details>
<summary>展开集群对照与日志回放，包括探针、调用计时、重启、筛选和重复计数</summary>

### 探针正常，能排除业务变慢吗

{cluster_observation(folder)}两路探测都绕过了增加等待的位置。这个[单 Pod 实验](HARNESS_TRANSFER.md#第五十一轮结果)说明排障时还需核实实际调用，未测试 V4 原有网络故障的端点识别率。

{catalog_observation(folder)}

### 推荐服务响应慢，能直接归给商品目录吗

{recommendation_observation(folder)}

{nested_choices(folder)}

### 慢加购应该先查商品目录还是购物车

{cart_priority(folder)}

{recovery_observation(folder)}

{restart_observation(folder)}

### 重读日志，哪些证据容易漏掉

{reread_observation(folder)}

{witness_observation(folder)}

{request_lookup_observation(folder, early)}

### 分开统计查看购物车和加购，能数清用户请求吗

{filter_observation(folder)}

{count_handoff_observation(folder)}

</details>

分母包括同题重复。交班合格、工具覆盖与整题得分分开看。公开统计无法替代私有原文核对。[分轮方法和限制](HARNESS_TRANSFER.md)说明样本选择及未达标结果。

在仓库根目录运行 `python -B -I -S scripts/harness_checkpoint.py --check` 可离线核对公开数据与本页是否一致。涉及原句的判断沿用已记录的复核结果，独立复判仍需私有原文。
"""


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--check", action="store_true")
    args = cli.parse_args()
    text = checkpoint()
    if args.check:
        if text != (ROOT / "HARNESS_CHECKPOINT.md").read_text(encoding="utf8"):
            cli.error("stale checkpoint")
        print("OK")
    else:
        sys.stdout.reconfigure(encoding="utf8")
        print(text, end="")


if __name__ == "__main__":
    main()
