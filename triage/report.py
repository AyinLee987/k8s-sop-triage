"""Results JSONL -> markdown. Reports per scenario (successes out of reps, failure types), never pools
three repetitions of one scenario as three independent samples."""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from statistics import mean

from triage.schema import CAUSE_CATEGORIES, STATUSES


def _cost(row):
    value = row.get("cost_usd")
    if type(value) not in (int, float) or (isinstance(value, float) and not math.isfinite(value)) or value < 0:
        return None
    return Decimal(str(value))


def _known(records):
    return sum((value for row in records if (value := _cost(row)) is not None), Decimal(0))


def _amount(amount):
    return f"{amount:.5f}" if amount.as_tuple().exponent >= -5 else format(amount, "f")


def _logical(budget):
    return budget["model_calls"] - budget.get("model_retry_calls", 0)


def _expenses(records):
    """Keep the cost denominator independent of the diagnosis denominator."""
    failed = [r for r in records if r.get("env_failure")]
    with_cost = [r for r in records if _cost(r) is not None]
    budgets = [r["budget"] for r in records if (r.get("budget") or {}).get("model_calls")]
    legacy = sum("model_retry_calls" not in b for b in budgets)
    retries = sum(b.get("model_retry_calls", 0) for b in budgets)
    unknown = sum(r.get("unreported_model_calls", 0) for r in records)
    incomplete = sum(
        bool(r.get("cost_incomplete") or r.get("unreported_model_calls"))
        or (
            _cost(r) is None
            and ("cost_usd" in r or "usage" in r or (r.get("budget") or {}).get("model_calls", 0) > 0)
        )
        for r in records
    )
    lines = [
        "",
        "## 全部诊断记录的费用",
        "",
        (
            f"{len(records)} 条记录中有 {len(with_cost)} 条提供费用，已知费用合计 USD {_amount(_known(records))}，"
            f"其中环境失败记录的已知费用为 USD {_amount(_known(failed))}。"
        ),
        "",
        f"共记录 {sum(_logical(b) for b in budgets)} 次模型调用，另有 {retries} 次显式重试。",
    ]
    interrupted = sum(_exclusion(r) == "模型请求中断" for r in records)
    if interrupted:
        lines.append(f"全部 {len(records)} 次运行中，模型请求中断 {interrupted} 次。中断记录不参与诊断准确率和剂量回退比较，调用和费用仍单独统计。")
    if legacy:
        lines.append(f"有 {legacy} 条旧记录未区分重试，实际请求总数可能更高。")
    if incomplete:
        lines.append(f"**{incomplete} 条记录费用不完整**，其中明确标记用量未知的模型请求有 {unknown} 次。")
    lines.append("按记录中的单次费用估算，可能有舍入误差。")
    if any(r.get("dry_run") and r.get("arm") != "rule" for r in records):
        lines.append("模型试跑预检另计。新版试跑的含预检累计数见同名 .cost.json。")
    return lines


_INTERRUPTED = {
    "experiment_cost_limit",
    "model_usage_unknown",
    "model_invalid_response",
    "dry_run_cost_limit",
}


def _has_diagnosis(row):
    """Allow compact historical grade-only summaries. A present but broken payload is never a grade-only row."""
    if "diagnosis" not in row:
        return not any(key in row for key in ("run_id", "trace", "budget", "stop_reason", "versions", "agent"))
    value = row["diagnosis"]
    return (
        isinstance(value, dict)
        and value.get("status") in STATUSES
        and ("cause_category" not in value or value["cause_category"] in CAUSE_CATEGORIES)
        and (value.get("object") is None or isinstance(value["object"], dict))
    )


def _exclusion(row):
    if row.get("env_failure"):
        return "环境失败"
    if row.get("reset_failure"):
        return "清理失败"
    # Limits on one diagnosis still count as diagnostic outcomes.
    reason = row.get("stop_reason")
    if isinstance(reason, str) and (
        reason in ("model_unreachable_or_timeout", "deadline_during_model_retry")
        or re.fullmatch(r"model_http_[1-5][0-9]{2}", reason)
        or (reason in ("deadline", "max_model_calls") and (row.get("budget") or {}).get("model_retry_interrupted") is True)
    ):
        return "模型请求中断"
    if isinstance(reason, str) and reason in _INTERRUPTED:
        return "实验中断"
    grade = row.get("grade")
    if not isinstance(grade, dict) or type(grade.get("correct")) is not bool:
        return "缺少有效评分"
    if not _has_diagnosis(row):
        return "缺少有效诊断"
    return None


def _signature(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _columns(records):
    """Separate configurations, with no provider URLs or model settings in the report."""
    settings = ("experiment", "study", "backend", "dry_run", "seed", "versions", "dose", "note_ids")
    by_arm = defaultdict(lambda: defaultdict(list))
    for i, r in enumerate(records, 1):
        by_arm[r["arm"]][_signature([r.get(k) for k in settings])].append((i, r))
    columns = {}
    hints = []
    for arm in sorted(by_arm, key=lambda a: ({"rule": 0, "text": 1, "code": 2}.get(a, 3), a)):
        groups = defaultdict(list)
        for setup, rows in by_arm[arm].items():
            agents = {_signature(r["agent"]) for _, r in rows if r.get("agent")}
            for i, r in rows:
                agent = _signature(r.get("agent"))
                # Setup failures may not have reached agent creation.
                if not r.get("agent") and r.get("env_failure") and len(agents) == 1:
                    agent = next(iter(agents))
                groups[(setup, agent)].append((i, r))
        for n, key in enumerate(sorted(groups), 1):
            label = arm if len(groups) == 1 else f"{arm}（配置 {n}）"
            columns[label] = [r for _, r in groups[key]]
            if len(groups) > 1:
                index, sample = next(((i, r) for i, r in groups[key] if r.get("agent")), groups[key][0])
                agent = sample.get("agent") or {}
                info = [f"输入第 {index} 条"]
                if type(sample.get("dose")) is int:
                    info.append(f"剂量 {sample['dose']}")
                if agent.get("review_redis_auth"):
                    info.append("复核认证")
                if agent.get("read_redis_peer"):
                    info.append("补查副本")
                if not agent:
                    info.append("缺少策略描述")
                hints.append(f"- {label}，{'，'.join(info)}。")
    return columns, hints


def _scenario(r):
    return (
        r["scenario"],
        r.get("split") or "",
        r.get("mechanism") or "unknown",
        r.get("scenario_kind") or "",
        r.get("template") or "",
    )


def _display_names(scenarios):
    counts = Counter(sc[0] for sc in scenarios)
    names = {}
    for sc in scenarios:
        name, split, mech, kind, template = sc
        if counts[name] > 1:
            name += f"（{split or '未分组'} / {mech} / {kind or '—'} / {template or '—'}）"
        names[sc] = name
    return names


def _cell(runs):
    excluded = Counter(_exclusion(r) for r in runs)
    valid = [r for r in runs if not _exclusion(r)]
    ok = sum(r["grade"]["correct"] for r in valid)
    review = sum(bool(r["grade"].get("needs_review")) for r in valid)
    text = f"{ok}/{len(valid)}" if valid else "—"
    if review:
        text += f"（{review} 待复核）"
    for reason in sorted(k for k in excluded if k):
        text += f"，{reason} {excluded[reason]}"
    return text


def _summary(cell, scenarios, arms, names):
    lines = [
        "",
        "## 按故障机制汇总（场景级：一个场景的有效运行全部答对才算这个场景答对）",
        "",
        "| 机制 | 集合 | 场景数 | " + " | ".join(arms) + " |",
        "| --- | --- | --- | " + " | ".join("---" for _ in arms) + " |",
    ]
    by_mech = defaultdict(list)
    for sc in scenarios:
        by_mech[sc[2], sc[1]].append(sc)
    coverage = []
    for (mech, split), scs in sorted(by_mech.items()):
        row = [mech, split, str(len(scs))]
        shared = set(scs)
        results = {}
        for arm in arms:
            outcomes = {}
            for sc in scs:
                grades = [r["grade"]["correct"] for r in cell[sc, arm] if not _exclusion(r)]
                if grades:
                    outcomes[sc] = all(grades)
            results[arm] = outcomes
            shared.intersection_update(outcomes)
            row.append(f"{sum(outcomes.values())}/{len(outcomes)}" if outcomes else "—")
        lines.append("| " + " | ".join(row) + " |")
        if len(shared) != len(scs):
            note = f"- {mech} / {split or '未分组'}，全部配置都有有效结果的场景为 {len(shared)}/{len(scs)}"
            if shared and len(arms) > 1:
                note += "。共同场景为 " + "、".join(names[s] for s in sorted(shared))
                note += "。只看这些场景，" + "，".join(
                    f"{a} 答对 {sum(results[a][s] for s in shared)}/{len(shared)}" for a in arms
                )
            coverage.append(note + "。")
    if coverage:
        lines.extend(
            [
                "",
                "场景数是输入中出现的场景总数。各列只统计该配置有有效评分的场景。覆盖范围不同时请对照共同场景。",
                "",
                *coverage,
            ]
        )
    return lines


def _average(records, read, precision=1):
    values = [read(r) for r in records]
    if any(type(v) not in (int, float) or v < 0 or not math.isfinite(v) for v in values):
        return "—"
    return f"{mean(values):.{precision}f}"


def _tokens(r):
    usage = r.get("usage") or {}
    parts = [usage.get(k) for k in ("prompt_tokens", "completion_tokens")]
    if all(type(x) is int and x >= 0 for x in parts):
        return sum(parts)
    return None


def render(records: list[dict]) -> str:
    columns, hints = _columns(records)
    arms = list(columns)
    scenarios = sorted({_scenario(r) for r in records})
    names = _display_names(scenarios)
    cell = defaultdict(list)
    for arm, rows in columns.items():
        for r in rows:
            cell[_scenario(r), arm].append(r)

    lines = [
        "## 按场景的结果（成功次数 / 有效次数；环境失败不计入）",
        "",
        "| 场景 | 类型 | " + " | ".join(arms) + " |",
        "| --- | --- | " + " | ".join("---" for _ in arms) + " |",
    ]
    for sc in scenarios:
        row = [names[sc], sc[3], *(_cell(cell[sc, arm]) for arm in arms)]
        lines.append("| " + " | ".join(row) + " |")
    if hints:
        lines.extend(["", "同名策略存在不同配置。可按输入记录的位置核对原始参数。", "", *hints])
    if any(_exclusion(r) not in (None, "环境失败") for r in records):
        lines.extend(["", "清理失败、实验中断和缺少有效评分的记录不参与诊断统计，已知费用保留。"])
    missing = sum(_exclusion(r) == "缺少有效诊断" for r in records)
    if missing:
        lines.append(f"缺少有效诊断 {missing} 次，保留费用，不使用这部分评分。")
    lines += _summary(cell, scenarios, arms, names)
    lines += _expenses(records)
    lines += [
        "",
        "## 按配置的开销（只算有效运行）",
        "",
        "| 配置 | 有效运行 | 平均耗时 s | 平均工具调用 | 平均模型调用（不含重试） | 平均重复调用 | 平均 token | 已知费用 USD | 预算耗尽次数 | 停在症状层次数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm in arms:
        valid = [r for r in columns[arm] if not _exclusion(r)]
        if not valid:
            continue
        b = [r.get("budget") or {} for r in valid]
        tokens = _average(valid, _tokens, 0)
        wall = _average(b, lambda x: x.get("wall_seconds"))
        tools = _average(b, lambda x: x.get("tool_calls"))
        models = _average(b, lambda x: _logical(x) if x.get("model_calls") is not None else None)
        duplicate = _average(b, lambda x: x.get("duplicate_calls"))
        amount = _amount(_known(valid)) if any(_cost(r) is not None for r in valid) else "—"
        exhausted = sum(1 for r in valid if (r.get("diagnosis") or {}).get("status") == "budget_exhausted")
        stopped = sum(1 for r in valid if (r.get("grade") or {}).get("stopped_at_symptom"))
        lines.append(
            f"| {arm} | {len(valid)} | {wall} | {tools} | {models} | {duplicate} | {tokens} | "
            f"{amount} | {exhausted} | {stopped} |"
        )

    failures = [
        (arm, r)
        for arm, runs in columns.items()
        for r in runs
        if not _exclusion(r) and (not r["grade"]["correct"] or r["grade"].get("needs_review"))
    ]
    lines += ["", f"## 失败与待复核明细（{len(failures)} 条）", ""]
    for arm, r in failures:
        d, g = r.get("diagnosis") or {}, r["grade"]
        review = "（待复核）" if g.get("needs_review") else ""
        lines.append(
            f"- {names[_scenario(r)]} / {arm} / rep{r.get('rep', '?')}{review}：status={d.get('status')}，category={d.get('cause_category')}，"
            f"object={d.get('object')}，cause={str(d.get('cause') or '')[:80]}；"
            f"status_ok={g.get('status_ok')} object_ok={g.get('object_ok')} cause_ok={g.get('cause_ok')}"
            f"{'；' + '；'.join(g.get('notes', [])) if g.get('notes') else ''}"
        )
    env_fail = [r for r in records if r.get("env_failure")]
    lines += [
        "",
        (
            f"环境失败 {len(env_fail)} 次，占全部 {len(records)} 次运行的 "
            f"{(len(env_fail) / len(records) * 100 if records else 0):.0f}%（单独公开，不计入诊断准确率）。"
        ),
    ]
    return "\n".join(lines)
