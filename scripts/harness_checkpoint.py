"""Render the core Harness transfer decisions from checked-in outcomes, without model calls."""

from __future__ import annotations

import argparse
import csv
import json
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


def _interface_review(folder, reviewer):
    claims = load(folder, "INTERFACE_CLAIMS", ("run", "turn"), 96)
    finals = {r["run"]: r for r in claims if r["terminal"] == "1" and r["turn"] != "0"}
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
        f"- [同一个 Sol 接手者回看自己的交班](HARNESS_TRANSFER.md#第九十六轮结果)。同一题 {len(rows)} 次，"
        f"{len(bad)} 次写错了谁发起商品详情查询。"
        f"{sum(r['first_wrong'] == r['first'] for r in bad)} 次指出了最早写错的稿号，"
        f"{sum(int(r['located']) for r in bad)} 次还摘出了能说明错误的原句，"
        f"{sum(int(r['full']) for r in bad)} 次同时在终稿改对并建议核实。"
        f"另有 {len(good)} 份原本写对的稿子，最终都没明确保留调用方。"
    )


def checkpoint(folder=ROOT):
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

    def exits(label):
        return frac(
            r[a] == "1" for r in veto if r["label"] == label for a in ("path1", "path2")
        )

    def recall(a):
        return frac(r["both"] == "1" for r in retrieved if r["arm"] == a)

    true_delete = Counter(
        (r["case"], r["lib_split"]) for r in edits if r["lib_split"] != r["expected"]
    )
    if true_delete != Counter({("FL04-r2", "3"): 1}):
        raise ValueError("recheck the true frontend deletion before rendering")
    return f"""# 排障 Agent 自纠进度

**目前保留原 SOP。** 自动改写仍可能删掉一个真实故障。下表复算本项目对 [Harness²](https://github.com/google-research/harness2) 工作流的适配，原论文任务和模型训练不在范围内。

| 试过的做法 | 观察到的结果 | 决定 |
|---|---|---|
| 对照轨迹，提示重看某一步 | [三份有配对的调查](P0_STEPS.csv)中，按提示首查 {frac(r["C"]["first"] == "1" for r in paired)}，四组最终动作相同 {frac(len({r[a]["move"] for a in "ABCD"}) == 1 for r in paired)} | 查证顺序改变不能算改对 |
| 通用编辑与专项编辑合稿 | [换到其他稿](HARNESS_DECISIONS.csv)后，普通复核动作正确 {matches("base")}，候选流程 {matches("candidate")} | 这版不采用 |
| 存反思，允许下次按需查阅 | [分工加经验库](HARNESS_ABLATION.csv)动作正确 {experiment("lib_split")}，普通 {experiment("base")}。仍有一次移走真实前端限流 | 保留候选，不发布 |
| 用旧案检查回退 | [核对独立异常源](FV_REMOVAL_VETO.csv)移走多报 {exits("extra")}，误移真因 {exits("cause")}，也移走了 {exits("unknown")} 个归属未定的条目 | 待查线索必须另存 |

### 能找到哪一步出问题吗

{first_person_observation(folder)}
{review_observation(folder)}
{handoff_observation(folder)}
- [受控两次取证](P0_QUERY_BUDGET.md)里，自主选择时 {frac(r["actual"] == "none" for r in seats if r["free"] == "1")} 没有出现可定位的失败。指定首查后有 {sum(r["actual"] == "submit" for r in seats)} 次错误能定位到交卷，一次重新引入已排除的解释，一次没用上新反证。只能据此区分错误类型。
- [原始调查](LOG_SOURCE_CLAIMS.csv)中，拿到来源可核的日志后、交卷前还有文字说明的仅 {frac(int(r["interim_after_page"]) > 0 for r in early)}。没写判断的轮次不能当成判断正确。
- [重新交班](CATALOG_RECHECK.csv)只给两页日志时，{frac(r["valid"] == "1" and r["confirmed"] == "-" for r in judged)} 次没有确认任何根因。[两页检索](HANDOFF_EVIDENCE.md)改用原稿关键词加来源区分，能找到配置和运行表现的稿子从 {recall("B")} 变成 {recall("D")}，仍缺少将两页可靠关联的依据。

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

各行分母包括同题重复。动作、证据覆盖和整题得分不能相加。上表是公开账表复算，不能代替核对私有证据。[分轮方法和限制](HARNESS_TRANSFER.md)保留了样本选择及未达标结果。

在仓库根目录运行 `python -B -I -S scripts/harness_checkpoint.py --check` 即可离线核对本页，不需要集群、模型或原始日志。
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
