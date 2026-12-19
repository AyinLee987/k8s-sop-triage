"""Locate dependencies of existing terminal checks, using only this visible conversation."""

from __future__ import annotations

from scripts import drift_answer_evidence, drift_followup, drift_followup_masks
from triage import decision_filters, tool_coach
from triage.redecision import require


def _background(reads, times, cited):
    """Time errors on this named Pod are context, never a causal attribution."""
    for n in times:
        origin = reads.get(n)
        if not origin or origin.state != "diagnostic":
            continue
        after = [
            r.pos
            for r in reads.values()
            if r.state == "nonempty" and r.pos["turn"] >= origin.pos["visible_from"] and origin.same_target(r)
        ]
        linked = [p["issued"] for p in after if p["issued"] in cited]
        if linked:
            first = decision_filters._first(after, "visible_from")
            yield {
                **origin.pos,
                "first_rows": first,
                "first_visible": reads[first[0]].pos["visible_from"],
                "linked": linked,
            }


def trace(messages, report):
    """The caller has frozen locate(). An unfinished draft has no terminal check to explain."""
    if report["last"] != "answer":
        return []
    base = drift_followup_masks._snapshot(messages)
    if not base:
        return []
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    issued = {req["id"]: pos["issued"] for pos, req, _ in arrivals}
    positions = {pos["issued"]: pos for pos, _, _ in arrivals}
    require(len(positions) == len(issued) == report["calls"])
    numbers = frozenset(positions)
    times = [r["issued"] for r in report.get("time_checks", ()) if r["stage"] == "reply"]
    reads = {}
    if times:
        for pos, req, reply in arrivals:
            if req["function"]["name"] == "fetch_pod_logs" and (r := drift_followup._read(pos, req, reply)):
                reads[pos["issued"]] = r

    cache = {frozenset(): base}

    def masked(hidden):
        if hidden not in cache:
            changed = drift_answer_evidence._without(messages, issued, hidden)
            cache[hidden] = drift_followup_masks._snapshot(changed)
        return cache[hidden]

    traces = []
    for key, (item, sources, related) in base.items():
        require(item["turn"] == report["turns"])
        cited = frozenset(sources + related)
        require(cited <= numbers)

        def effect(hidden, k=key):
            return drift_followup_masks._difference(base, masked(hidden), k)

        trace_row = {
            **drift_followup_masks._label(key),
            "submitted": item["turn"],
            "without_tools": effect(numbers),
            "without_cited": effect(cited),
            "only_cited": effect(numbers - cited),
            "pages": [
                {**positions[n], "overlap": n in related, "without": effect(frozenset({n}))}
                for n in sorted(cited)
            ],
            "time_context": list(_background(reads, times, sources)),
        }
        for page in trace_row["pages"]:
            if page["without"] != "new_source":
                continue
            hidden = frozenset({page["issued"]})
            remaining = masked(hidden)[key][1]
            require(set(remaining) <= numbers - hidden)
            # A previously overlapping page can now be the primary source.
            added = sorted(set(remaining) - set(sources))
            page["remaining_sources"] = remaining
            if added:
                page["replacement"] = [positions[n] for n in added]
                page["without_both"] = effect(hidden.union(added))
        traces.append(trace_row)
    return traces


_WHEN_HIDDEN = {
    "same": "该项不变",
    "absent": "该项不再出现",
    "new_source": "仍可复核，来源改变",
    "other_overlap": "重复记录说明改变",
    "changed": "仍可复核，细节改变",
}


def _numbers(ids):
    return "、".join(f"#{n}" for n in ids)


def describe(row):
    name = row["field"] or "报告格式"
    if row["line"]:
        name = f"正文第 {row['line']} 行"
    head = f"第 {row['submitted']} 轮提交的 {name}。"
    if not row["pages"]:
        return head + "遮住全部工具回包正文，" + _WHEN_HIDDEN[row["without_tools"]] + "。"
    parts = [head]
    for p in row["pages"]:
        parts.append(
            f"第 {p['visible_from']} 轮可见 #{p['issued']}，单独遮掉它，" + _WHEN_HIDDEN[p["without"]] + "。"
        )
        if "replacement" in p:
            seen = "、".join(f"第 {r['visible_from']} 轮的 #{r['issued']}" for r in p["replacement"])
            parts.append(f"改用{seen}，连同这些替代页一起遮掉，" + _WHEN_HIDDEN[p["without_both"]] + "。")
    if len(row["pages"]) > 1:
        parts.append("一起遮掉这些页，" + _WHEN_HIDDEN[row["without_cited"]] + "。")
    for t in row["time_context"]:
        parts.append(
            f"同名 Pod 第 {t['turn']} 轮 #{t['issued']} 的时间报错在第 {t['visible_from']} 轮可见。"
            f"第 {t['first_visible']} 轮首次看到后查有数据（{_numbers(t['first_rows'])}），"
            f"本项复核引用 {_numbers(t['linked'])}。"
        )
    return "".join(parts)
