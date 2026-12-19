"""Link separately verified table-to-jq observations to an archived finding by issue number."""

from __future__ import annotations

from collections import Counter

from scripts import drift_metadata_followup, drift_metadata_rows
from triage.redecision import require


def attach(history, archive, rows):
    """Keep only links whose two ends passed the original receipt and archive checks."""
    by_id = {row["issued"]: row for row in rows if row.get("tool") == "table"}
    if not by_id:
        return
    origins = drift_metadata_followup.audit(history, archive)
    for source, snapshot in zip(origins, drift_metadata_rows._compare(history, origins), strict=True):
        row = by_id.get(source["issued"])
        if not row:
            # The metadata reader may support shapes beyond the verified locator.
            continue
        keys = ("issued", "turn", "visible_from", "archive")
        require(all(source[k] == snapshot[k] == row[k] for k in keys))
        versions = {v["issued"]: v for v in snapshot.get("pages", [])}
        pages = []
        for page in source["peers"]:
            version = versions.get(page["issued"])
            if version:
                require(all(version[k] == page[k] for k in (*keys, "phase")))
            item = {k: page[k] for k in (*keys, "phase", "same_selectors", "state")}
            if page["phase"] == "later" and page["same_selectors"] and "values" in page:
                item["projection"] = page["values"]
            if version and version["state"] == "compared":
                item["comparison"] = {
                    k: version[k] for k in ("with_revision", "without_revision", "unpaired_original")
                }
            pages.append(item)
        row["cross_tool"] = {
            "resource": snapshot["resource"],
            "table_filter": source["text_filter"],
            "original": snapshot["state"],
            **({"shown": snapshot["shown"]} if "shown" in snapshot else {}),
            "pages": pages,
        }


def _values(pages):
    return [p for p in pages if p.get("projection", {}).get("nonblank")]


def _pairs(pages):
    return [p for p in pages if p.get("comparison", {}).get("with_revision")]


def counts(rows):
    result = Counter()
    for row in rows:
        if "cross_tool" not in row:
            continue
        pages = row["cross_tool"]["pages"]
        later = [p for p in pages if p["phase"] == "later"]
        values = _values(later)
        result.update(
            eligible=1,
            later=bool(later),
            same_selectors=any(p["same_selectors"] for p in later),
            values=bool(values),
            named=any(p["projection"]["named"] for p in values),
            matched=bool(_pairs(later)),
            earlier_match=any(p["phase"] == "earlier" for p in _pairs(pages)),
            parallel_match=any(p["phase"] == "parallel" for p in _pairs(pages)),
        )
    return result


def _joint(pages):
    return "、".join(f"#{p['issued']} 有 {p['comparison']['with_revision']} 个" for p in _pairs(pages)) or "—"


def _description(page):
    info = page["projection"]
    tags = ["具名" if info["named"] else "无对象名"]
    if info["selected"]:
        tags.append("另筛对象")
    return f"#{page['issued']} 有 {info['nonblank']} 个值（{'，'.join(tags)}）"


def _original(info):
    if info["original"] == "visible":
        return f"显示 {info['shown']} 行"
    if info["original"] == "unverified" and info["resource"] == "endpointslices":
        return "切片未逐行核对"
    return {"unverified": "原行未核实", "empty": "空表", "diagnostic": "报错"}[info["original"]]


def _shared(label, rows):
    sources = {}
    cross = set()
    for row in rows:
        for n in row.get("single_page", {}).get("issued", []):
            sources.setdefault(n, set()).add(row["issued"])
        for page in _values(row.get("cross_tool", {}).get("pages", [])):
            n = page["issued"]
            cross.add(n)
            sources.setdefault(n, set()).add(row["issued"])
    for n in sorted(cross):
        if len(sources[n]) > 1:
            ids = "、".join(f"#{i}" for i in sorted(sources[n]))
            yield f"{label} 的 #{n} 同时为 {ids} 提供了证据，只算一页。"


def render(report):
    counts = report["cross_tool"]
    if not counts.get("eligible"):
        return []
    lines = [
        "## 换用 jq 后有没有读到原来的键？",
        "",
        (
            f"单独核对 {counts['eligible']} 次表格取值问题。{counts['later']} 次后来用 jq 查同种资源，"
            f"{counts['values']} 次在标签和字段选择器相同的页上读到非空值，{counts['named']} 次还显示了对象名。"
        ),
        "",
        (
            "仅核对发布序号和切片服务标签。末两列只比较 ReplicaSet 名称、创建时间和是否有版本值，"
            "不证明 UID 相同。列出早先和并行页作对照，不计作后查。各页可能重叠，不能相加。"
            "原表的整行筛选和后查的对象筛选可能不同。破折号表示未核实。"
        ),
        "",
        "| 调查 | 原请求 | 原表 | 整行筛选 | 后查 jq | 同选择器的目标值 | 后查同名同创建时间 | 早先或并行的匹配 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for label, record in sorted(report["records"].items()):
        for row in record["rows"]:
            if not (info := row.get("cross_tool")):
                continue
            later = [p for p in info["pages"] if p["phase"] == "later"]
            prior = [p for p in info["pages"] if p["phase"] != "later"]
            cells = [
                label,
                f"#{row['issued']}",
                _original(info),
                "有" if info["table_filter"] else "无",
                "、".join(f"#{p['issued']}" for p in later) or "—",
                "、".join(_description(p) for p in _values(later)) or "—",
                _joint(later),
                _joint(prior),
            ]
            lines.append("| " + " | ".join(cells) + " |")
    for label, record in sorted(report["records"].items()):
        for note in _shared(label, record["rows"]):
            lines.extend(["", note])
    return lines
