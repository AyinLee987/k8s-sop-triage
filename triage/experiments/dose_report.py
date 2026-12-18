"""Dose comparisons stay within a study, configuration and set of completed repetitions."""

from __future__ import annotations

import json
from collections import defaultdict

from triage import report

_INTERRUPTED = {
    "experiment_cost_limit",
    "model_usage_unknown",
    "model_invalid_response",
    "dry_run_cost_limit",
}


def _valid(row):
    # A local per-diagnosis call limit is still a diagnostic result. A global
    # spending stop or an unusable provider reply interrupts the experiment.
    return (
        not row.get("env_failure")
        and not row.get("reset_failure")
        and row.get("stop_reason") not in _INTERRUPTED
        and isinstance(row.get("grade"), dict)
        and type(row["grade"].get("correct")) is bool
    )


def _rate(rows):
    valid = [r for r in rows if _valid(r)]
    if not valid:
        return "—"
    ok = sum(r["grade"]["correct"] for r in valid)
    return f"{ok / len(valid) * 100:.0f}%（{ok}/{len(valid)}）"


def _key(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _agent(row):
    # The study varies the length of this addition by design. Everything
    # else, including tool policy and provider options, must stay fixed.
    agent = row.get("agent") or {}
    return _key({k: v for k, v in agent.items() if k != "sop_extra_chars"})


def _blocked(rows):
    if any(not _valid(r) for r in rows):
        return True
    reps = [r.get("rep", 1) for r in rows]
    if not all(type(i) is int and i >= 1 for i in reps) or len(reps) != len(set(reps)):
        return True
    # Older files do not say how many repetitions were planned. Use only
    # their explicit observed pairs, never impute a missing repetition.
    planned = {("planned_reps" in r, _key(r.get("planned_reps"))) for r in rows}
    if len(planned) > 1:
        return True
    if rows and "planned_reps" in rows[0]:
        n = rows[0]["planned_reps"]
        if type(n) is not int or n != len(reps) or max(reps) != n:
            return True
    if len({_key(r.get("note_ids")) for r in rows}) > 1:
        return True
    for row in rows:
        if "note_ids" in row:
            ids = row["note_ids"]
            if not isinstance(ids, list) or len(ids) != row["dose"] or len(set(map(_key, ids))) != len(ids):
                return True
    return False


def _paired(base, changed):
    if not base or not changed or _blocked(base) or _blocked(changed):
        return False
    fields = ("rep", "planned_reps", "note_ids")
    if len({tuple(k in r for k in fields) for r in base + changed}) != 1:
        return False
    if len({_key([r.get("scenario_kind"), r.get("mechanism")]) for r in base + changed}) != 1:
        return False
    return {r.get("rep", 1) for r in base} == {r.get("rep", 1) for r in changed}


def _regressions(cells, doses):
    lines = ["", "## 回退明细", ""]
    if 0 not in doses:
        return [*lines, "缺少剂量 0 的基线，无法判断回退。"]
    if len(doses) == 1:
        return [*lines, "只记录了剂量 0，无法判断回退。"]
    events = []
    paired = skipped = 0
    for arm, rows in cells:
        by = defaultdict(list)
        for r in rows:
            by[(r["scenario"], r["split"], r["dose"])].append(r)
        for sc, split in sorted({k[:2] for k in by}):
            base = by[sc, split, 0]
            for dose in doses:
                if dose == 0:
                    continue
                changed = by[sc, split, dose]
                if not _paired(base, changed):
                    skipped += 1
                    continue
                paired += 1
                if not all(r["grade"]["correct"] for r in base):
                    continue
                bad = [r for r in changed if not r["grade"]["correct"]]
                if bad:
                    first = min(bad, key=lambda r: r.get("rep", 1))
                    diagnosis = first.get("diagnosis") or {}
                    target = (diagnosis.get("object") or {}).get("name")
                    resource = f"，对象为 {target}" if target else ""
                    symptom = "，停在症状层" if first["grade"].get("stopped_at_symptom") else ""
                    events.append(
                        f"- {arm} / {sc}（{split}）/ 剂量 {dose}，{len(bad)}/{len(changed)} 次出错，"
                        f"首次出错在第 {first.get('rep', 1)} 次，类别为 {diagnosis.get('cause_category') or '未知'}"
                        f"{resource}{symptom}。"
                    )
    lines.append(f"完整配对 {paired} 组，缺失、中断或重复等无法配对 {skipped} 组。")
    if not paired:
        lines.append("没有完整配对，无法判断回退。")
    elif not events:
        lines.append("在可比较的组中没有发现回退。")
    else:
        lines += ["", *events]
    return lines


def _group(records):
    arms = {r["arm"] for r in records}
    listings = []
    for arm in sorted(arms, key=lambda k: ({"rule": 0, "text": 1, "code": 2}.get(k, 3), k)):
        rows = [r for r in records if r["arm"] == arm]
        groups = defaultdict(list)
        known = {_agent(r) for r in rows if r.get("agent")}
        for r in rows:
            # A setup failure can precede agent creation. With multiple
            # configurations, leave it separate instead of guessing a policy.
            key = _agent(r)
            if not r.get("agent") and len(known) == 1 and r.get("env_failure"):
                key = next(iter(known))
            groups[key].append(r)
        for i, key in enumerate(sorted(groups), 1):
            label = arm if len(groups) == 1 else f"{arm}（配置 {i}）"
            listings.append((label, groups[key]))
    return listings


def _render(rows):
    cells = _group(rows)
    doses = sorted({r["dose"] for r in rows})
    lines = [
        "## 各剂量的结果",
        "",
        "| 配置 | 剂量（条） | 开发集正确率 | 保留集正确率 | 停在症状层 | 平均 token | 已知费用 USD | 排除次数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for arm, settings in cells:
        for d in doses:
            cell = [r for r in settings if r["dose"] == d]
            dev = _rate([r for r in cell if r["split"] == "dev"])
            hold = _rate([r for r in cell if r["split"] == "holdout"])
            stopped = sum(1 for r in cell if _valid(r) and r["grade"].get("stopped_at_symptom"))
            tokens = [
                r["usage"]["prompt_tokens"] + r["usage"]["completion_tokens"] for r in cell if r.get("usage")
            ]
            average = f"{sum(tokens) / len(tokens):.0f}" if tokens else "—"
            amount = (
                report._amount(report._known(cell)) if any(report._cost(r) is not None for r in cell) else "—"
            )
            excluded = sum(not _valid(r) for r in cell)
            lines.append(f"| {arm} | {d} | {dev} | {hold} | {stopped} | {average} | {amount} | {excluded} |")
    lines += [
        "",
        "环境或清理失败、费用中断、无效模型回包和缺失评分不计入正确率。单题耗尽工具或模型次数仍计入。",
        "正确率按有效记录统计。重复记录会影响正确率，涉及重复轮次的整组不判断回退。",
        "费用和用量包含可核实的中断记录，以累计费用文件为准。",
        "同一配置、场景和集合在剂量 0 时每次都对，且相同重复轮次中增加经验后出现错误，才列为回退。",
    ]
    lines.extend(_regressions(cells, doses))
    return "\n".join(lines)


def render_dose_report(records: list[dict]) -> str:
    studies = defaultdict(list)
    for row in records:
        if row.get("experiment") == "overfit":
            studies[_key([row.get(k) for k in ("study", "backend", "seed", "versions")])].append(row)
    if not studies:
        return "没有剂量实验记录。"
    reports = []
    for i, rows in enumerate(studies.values(), 1):
        if len(studies) > 1:
            reports.append(f"# 实验分组 {i}（{len(rows)} 条记录）")
        reports.append(_render(rows))
    reports.append("需要多个剂量和多次重复呈现稳定趋势，才能进一步判断过拟合。")
    return "\n\n".join(reports)
