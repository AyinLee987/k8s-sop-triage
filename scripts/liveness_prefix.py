"""R352. Recover an early receipt prefix and its independently measured liveness panel."""

import re
from itertools import pairwise

from scripts import relay_sessions as intake
from scripts import selective_probe_score as old
from scripts import selective_probe_sessions as s
from scripts import ticket_probe_archive as archive

h, need, inp = intake.h, intake.need, intake.inp
DOC = archive.DOC.with_name("LIVENESS_PREFIX.json")
DIGEST = "052276581217d93004ada28fe687bd4a7a5784e7b63c51294ba959e2b2beb5bf"
ARMS = "ABC"
# Native commands are serialized by the MCP server. There are no model batch
# identifiers. Require a well-separated break in server activity, not a turn ID.
SECOND = 10**9
METRIC = re.compile(
    r"(?i)prober_(?:probe_|duration)|probe_duration_seconds|成功中超过\s*100|slow_100|100\s*ms.{0,30}(?:count|probe)"
)
PANEL = 101
NOTE = "附表编号从 101 起，为同一工单附近节点对各容器的存活检查。success 为成功次数，failed 为失败次数，unknown 为结果未知次数。若有慢次数字段，只计成功里超过 100 毫秒的次数。空值是未提供。缺行或成功都不能排除故障，慢不能单独确定原因。"


def boundary(wires):
    need(len(wires) > 8)
    previous = 0
    for item in wires:
        need(previous <= item["began"] <= item["encoded"])
        previous = item["encoded"]
    gaps = [b["began"] - a["encoded"] for a, b in pairwise(wires[:9])]
    splits = [
        max(i for i, g in enumerate(gaps, 1) if g >= j * SECOND)
        for j in (1, 2, 5)
        if max(gaps) >= j * SECOND
    ]
    need(len(splits) == 3 and len(set(splits)) == 1)
    return splits[0], round(gaps[splits[0] - 1] / 10**6)


def ticket(text, book):
    [(symptom, summary)] = inp.TICKET.findall(text)
    _, sep, timing = text.rpartition("工单用户采样的起点 ")
    need(sep and "跨度见工单" in timing and "\n" not in timing.strip())
    return {
        k: inp.clean(x, book)
        for k, x in (("用户反馈", symptom), ("监控", summary), ("时间", timing))
    }


def accesses(folder, book, *, complete=False):
    read = s.audit.audit.prior.r.read_numbered
    calls = read(folder)
    replies = iter(read(folder / "observed"))
    wires = read(folder / "transport")
    end, gap = boundary(wires)
    if complete:
        end = len(wires)
    need(float((folder / "opened").read_text()) <= wires[0]["began"] / SECOND)
    need(wires[-1]["encoded"] / SECOND <= float((folder / "end").read_text()))
    pages = []
    overlap = False
    for c, w in zip(calls, wires, strict=True):
        n = c["n"]
        need(" ".join(w["command"]) == c["op"])
        kind = w["command"][0]
        need(kind in s.audit.audit.log.ALLOWED)
        row = {"号": n, "工具": kind, "状态": "failed", "回包": []}
        if "digest" in c:
            obs = next(replies)
            need(
                not w["error"]
                and obs["sha"] == w["sha"] == s.audit.audit.log.checksum(obs["data"])
            )
            need(obs["args"]["command"].split() == w["command"])
            if n <= end:
                text = obs["data"]
                overlap |= bool(METRIC.search(text))
                row["参数"] = inp.clean(h.encode(obs["args"]), book)
                if text.strip() and text != "(no rows)":
                    row["状态"] = "returned"
                    row["回包"] = inp.shorten(inp.clean(text, book))
                else:
                    row["状态"] = "empty"
        else:
            need(w["error"])
        if n <= end:
            pages.append(row)
    need(not next(replies, None) and len(pages) == end)
    return pages, {
        "break_ms": gap,
        "kept": end,
        "total": len(wires),
        "overlap": overlap,
    }


def panels(probe, arm):
    need(arm in ARMS)
    if arm == "A":
        return []
    rows = []
    for i, r in enumerate(probe["rows"], PANEL):
        item = {
            k: r[k]
            for k in (
                "service",
                "container",
                "mode",
                "status",
                "success",
                "failed",
                "unknown",
            )
        }
        if arm == "C":
            item["慢次数"] = r["slow"] if r["status"] == "ok" else None
        rows.append({"号": i, **item})
    return rows


def capture(paper, folder, raw, *, complete=False):
    book = {}
    intro = ticket(paper["ticket"], book)
    logs, source = accesses(folder, book, complete=complete)
    probe = paper["probe"]
    archive.check_rows(probe["rows"])
    begin = float((folder / "opened").read_text())
    margin = begin - raw["end"]["end"]
    need(
        raw["start"]["end"]
        < raw["observed"]
        <= raw["end"]["start"]
        <= raw["end"]["end"]
    )
    need(raw["projection"] == probe["rows"])
    meta = {
        **source,
        "opened_after_ms": round(margin * 1000),
        "offsets": probe["offsets"],
        "available": margin >= 0,
        "delivered": h.digest([intro, logs]),
        "probe": h.digest(probe),
        "rows": len(probe["rows"]),
        "kinds": [p["工具"] for p in logs],
        "usable": inp.choices(logs),
    }
    rows = probe["rows"] if meta["available"] else []
    meta["rules"] = {m: s.audit.route.choose(rows, m) for m in ("failed", "slow")}
    return {
        "intro": intro,
        "logs": logs,
        "panel": {a: panels(probe, a) if rows else [] for a in ARMS},
    }, meta


def collect(root, *, complete=False):
    previous = h.get(archive.DOC)
    need(h.digest(previous) == archive.DIGEST)
    second = h.get(old.LOCK)
    need(h.digest(second) == old.LOCK_DIGEST)
    cases = {}
    papers = {}
    for local, audit in (("isolated287", s.base.audit), (s.FRESH, s.audit)):
        folder = root / local
        original = audit.complete(folder)
        for row in audit.receipt(folder):
            k = row["case"]
            item = original[k]
            if local == "isolated287":
                need(archive.projection(item) == previous["cases"][k])
            else:
                need(s.project(item) == second["observations"][k])
            need(k not in cases)
            seat = folder / "seats" / row["seats"]["A"]
            raw = h.get(folder / row["slot"] / "measure.json")
            papers[k], cases[k] = capture(item, seat, raw, complete=complete)
    need(len(cases) == 11)
    return dict(sorted(cases.items())), papers


def verified():
    pages = h.get(DOC)
    need(h.digest(pages) == DIGEST and len(pages) == 11)
    return pages
