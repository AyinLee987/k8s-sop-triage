"""Join completed-run outcomes to frozen local hints. Never include this material in a decision prompt."""

from __future__ import annotations

from collections import defaultdict

from triage import container_evidence, endpoint_groups, tool_outcome

_RESULT = {
    "diagnostic": "出现工具诊断",
    "empty": "返回空结果",
    "nonempty": "返回非空",
    "unverified": "回包未核实",
}
_FIELD = {"addresses": "地址", "ports": "端口"}
_SCOPE = {"same": "资源范围相同", "changed": "资源范围有变", "unknown": "范围未核实"}


def _key(item):
    return tuple(item[k] for k in ("call", "issued", "turn", "visible_from", "code"))


def _requested(raw, rows):
    """Refine only existing later links. Never add a link or pool independent pages."""
    candidates = [
        (row, link)
        for row in rows
        for link in row["links"]
        if link["evidence"].startswith("endpoint_") and "ports" in link["fields"] + link["missing"]
    ]
    if not candidates:
        return {}
    view = endpoint_groups.inspect(raw, detailed=True)
    if view["state"] != "ready":
        return {}

    def position(item):
        return item["call"], item["turn"], item["visible_from"]

    details = {}
    for row, link in candidates:
        groups = [g for g in view["groups"] for e in g["errors"] if position(e) == position(row)]
        if len(groups) != 1:
            continue
        (group,) = groups
        pages = [p for p in group["pages"] if p["call"] == link["call"]]
        if not pages:
            # A numeric witness can be irrelevant to every requested attribute.
            # Absence of proof never implies that the attribute is unset.
            fields, missing = [], group["targets"]
        else:
            if len(pages) != 1:
                continue
            (page,) = pages
            if position(page) != position(link) or page["ready_label"] != link["ready_label"]:
                continue
            if {"error": row["call"], "relation": "later"} not in page["timing"]:
                continue
            fields, missing = page["fields"], page["missing"]
        details[row["call"], link["call"]] = {"fields": fields, "missing": missing}
    return details


def attach(raw, hints):
    """Only attach to matching, independently confirmed rows. Keep earlier decisions untouched."""
    view = tool_outcome.review(raw)
    index = {_key(row): row for row in view["rows"]} if view else {}
    active = {h["call"] for h in hints if h["confirmed"] and _key(h) in index}
    details = _requested(raw, (r for r in index.values() if r["call"] in active))
    for hint in hints:
        if not hint["confirmed"]:
            continue
        row = index.get(_key(hint))
        if not row:
            hint["after"] = {"evidence_state": "unavailable", "links": []}
            continue
        after = {"evidence_state": row["evidence_state"], "links": []}
        for link in row["links"]:
            values = details.get((row["call"], link["call"]))
            after["links"].append({**link, "requested": values} if values else link)
        if (again := row.get("recurrence")) and again["source"] in active:
            after["recurrence"] = again
        hint["after"] = after
    return container_evidence.restrict(view.get("container_links", []), active) if view else []


def overview(rows):
    hits = matched = recurrent = available = 0
    requests, drafts, sources, combined = set(), set(), set(), set()
    snapshots = []
    for i, row in enumerate(rows):
        for link in row.get("container_links", []):
            snapshots.append((row["source"], link["call"]))
            sources.update((i, n) for n in link["for_calls"])
            combined.add((i, link["call"]))
        for hint in row["hints"]:
            if "after" not in hint:
                continue
            after = hint["after"]
            available += after["evidence_state"] != "unavailable"
            hits += 1
            matched += bool(after["links"])
            if after["links"]:
                sources.add((i, hint["call"]))
            recurrent += "recurrence" in after
            for link in after["links"]:
                key = (i, link["call"])
                requests.add(key)
                if link["same_preview"]:
                    drafts.add(key)
    if hits and not available:
        return f"事后对照暂不可用。{hits} 条已核实提示仅保留当时的判断。"
    if hits:
        covered = f"全部 {hits} 条已核实提示" if hits == available else f"{hits} 条已核实提示中的 {available} 条"
        scope = "按同工具统计，" if snapshots else ""
        note = (
            f"事后对照覆盖{covered}。{scope}{matched} 条关联到 {len(requests)} 次不同的后续请求，"
            f"其中 {len(drafts)} 次参数与修正稿一致。另查到 {recurrent} 次同类报错复发。"
            "原调查未启用提示实验，不能据此计算采纳率。"
        )
        if snapshots:
            # The local writer admits only unique FL, incident or trace JSON file names.
            # Link to the existing Markdown heading, independent of random packet identifiers.
            jumps = "、".join(
                f"[{name} #{call}](#{name.lower().replace('.', '')})" for name, call in snapshots
            )
            note += (
                f"\n事后对照另有 {len(snapshots)} 份跨工具容器补查，见 {jumps}。"
                f"合并去重后，{len(sources)} 条提示关联到 {len(combined | requests)} 次后续请求。"
            )
        return note


def _fields(names):
    return "和".join(_FIELD[name] for name in names)


def _comparison(item):
    facts = []
    if item["same_preview"]:
        facts.append("参数与修正稿一致")
    if item["repeat"]:
        facts.append("重复原参数")
    if item["same_error"]:
        facts.append("同类报错再次出现")
    elif "reply" in item:
        facts.append(_RESULT[item["reply"]])
    evidence = item["evidence"]
    if evidence.startswith("endpoint_"):
        if requested := item.get("requested"):
            if requested["fields"]:
                facts.append("有" + endpoint_groups._names(requested["fields"]))
            if requested["missing"]:
                facts.append("本页未核实" + endpoint_groups._names(requested["missing"]))
        else:
            facts.append("有" + _fields(item["fields"]))
            if item["missing"]:
                facts.append("仍缺" + _fields(item["missing"]))
            if "ports" in item["fields"] + item["missing"]:
                facts.append("仅按端口号对照，具体字段未复核")
        if item["ready_label"]:
            facts.append("字段名不能证明端点就绪")
    elif evidence == "columns_repaired":
        facts.append("表格按修正列返回数据，需核对对象")
    elif evidence == "columns_dropped":
        facts.append("表格去掉了问题列，原字段仍需核实")
    elif evidence.startswith("log_"):
        if evidence == "log_unknown":
            facts.append("同一 Pod 的日志页，原缺失值未知")
        elif evidence == "log_changed":
            facts.append("同一 Pod 返回了日志")
        elif evidence == "log_page":
            facts.append("需核对目标日志行")
        if item["changed"]:
            facts.append("修改了 " + "、".join(item["changed"]))
    elif evidence == "query_changed_projection":
        facts.append("改了查询要返回的字段")
        result = item["query_result"]
        facts.append(_RESULT.get(result, "回包未分类" if result == "unknown" else "出现工具诊断"))
    elif evidence == "query_exact":
        facts.append("需核对具体内容")
    return "，".join(facts) + "。"


def _numbers(calls):
    return "、".join(str(n) for n in calls)


def notes(hints, snapshots=()):
    """Print each later call once, preserving distinct comparisons against its original targets."""
    unavailable, unsupported, unmatched = [], [], []
    supplemented = {n for link in snapshots for n in link["for_calls"]}
    calls, groups = {}, defaultdict(lambda: defaultdict(list))
    lines = []
    for hint in hints:
        if "after" not in hint:
            continue
        source = hint["call"]
        after = hint["after"]
        if again := after.get("recurrence"):
            match = "原参数重现" if again["exact"] else "参数有变"
            lines.append(
                f"- 同类报错　调用 {source} 与此前已见的 {again['source']} 同类，{match}，{_SCOPE[again['target']]}。"
            )
        if after["evidence_state"] == "unsupported":
            unsupported.append(source)
        elif after["evidence_state"] != "checked":
            unavailable.append(source)
        elif not after["links"] and source not in supplemented:
            unmatched.append(source)
        for link in after["links"]:
            n = link["call"]
            calls[n] = link
            groups[n][_comparison(link)].append(source)
    for n in sorted(calls, key=lambda k: calls[k]["issued"]):
        r = calls[n]
        sent = f"（发出序号 {r['issued']}）" if r["issued"] != n else ""
        lines.append(f"- 事后对照　调用 {n} 在第 {r['turn']} 轮发出{sent}，第 {r['visible_from']} 轮可见。")
        for comparison, sources in groups[n].items():
            lines.append(f"  - 对应原调用 {_numbers(sources)}，{comparison}")
    for link in snapshots:
        lines.append("- 跨工具补查　" + container_evidence.describe(link))
    for numbers, reason in (
        (unmatched, "未找到符合条件的后续对照"),
        (unsupported, "暂不支持目标字段核验"),
        (unavailable, "轨迹或回执不足，跳过后续对照"),
    ):
        if numbers:
            lines.append(f"- 事后核对　调用 {_numbers(numbers)}，{reason}。")
    return lines
