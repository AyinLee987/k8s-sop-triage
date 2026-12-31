"""R376. Request visibility in sealed R374–375 handoffs, before looking up causes."""

import re
from collections import Counter
from typing import NamedTuple

from scripts import cadence_inputs as ci
from scripts import dispatch_intake as d
from scripts import early_owner as t
from scripts import pod_window as cpu
from scripts.secondary_review import read_ticket

h, need, inp = t.h, t.need, t.view.inp
DOC = d.DOC.with_name("REQUEST_COVERAGE.json")
DIGEST = "7a50c09d34f546e0f2575d8197e91a8de723867f36f33b106454a7ae88377ac1"
TOKEN = re.compile(r"[a-zA-Z0-9_-]+")
BINS = [f"{r}_{speed}" for r in sorted(ci.ROUTES) for speed in ("fast", "slow")]


class Sample(NamedTuple):
    bucket: str
    start: int
    end: int
    clean: bool
    kept: bool


def sources(root):
    for era, audit in (
        ("isolated287", t.view.s.base.audit),
        (t.view.s.FRESH, t.view.s.audit),
        (t.archive.older.audit.FOLDER, t.archive.older.audit),
        (t.archive.newer.s.audit.FOLDER, t.archive.newer.s.audit),
    ):
        folder = root / era
        for row in audit.receipt(folder):
            k = row["case"]
            if k != "H01":
                yield k, folder / row["slot"], folder / "seats" / row["seats"]["A"]


def endpoints(ticket):
    result = {}
    for line in ticket.split(cpu.START)[1].splitlines():
        if line.startswith("第 "):
            m = re.fullmatch(r"第 ([0-9、]+) 行  (.+)", line)
            need(m)
            if m[2] == cpu.MISALIGNED:
                continue
            a, b = [ci.timestamp_ns(v) for v in m[2].split(" 至 ")]
            need(a is not None and b is not None and a < b)
            for n in m[1].split("、"):
                need(int(n) not in result)
                result[int(n)] = (a, b)
    return result


def counters(ticket, raw, stream, cut):
    found = [r for _, _, r in stream[:cut] if r and r["args"] == {"command": "pods"}]
    inventory = {}
    if found:
        pods = [
            cpu.release.parse_object(line) for line in found[-1]["data"].splitlines()
        ]
        inventory = {name: v for (_, name), v in cpu.release.unique(pods).items()}
    table = cpu.table(ticket, raw, inventory)["rows"]
    names = [
        line.split("|")[1].strip()
        for line in ticket.split(cpu.START)[1].splitlines()
        if line.startswith("|")
    ][2:]
    times = endpoints(ticket)
    result = {}
    for i, (name, row) in enumerate(zip(names, table, strict=True), 1):
        reported = row["endpoints_ms"]
        need(isinstance(reported, list) == (i in times))
        if i in times:
            for stamp, ms in zip(times[i], reported, strict=True):
                need(abs(1000 * (stamp / 1e9 - raw["observed"]) - ms) <= 1)
        result[row["service"]] = (name, row, times.get(i))
    return table, result


def select(stream, first):
    """Freeze the first spanning page as in R317. Validate the source during extraction."""
    for call, _, r in stream:
        if not (r and ci.is_front(call["op"]) and set(r["args"]) == {"command"}):
            continue
        stamps = [
            ci.timestamp_ns(line.partition(" ")[0]) for line in r["data"].splitlines()
        ]
        if stamps and None not in stamps and min(stamps) <= first <= max(stamps):
            return call["n"]
    return None


def visible_lines(text):
    """Whole lines only. Never splice the two excerpts."""
    lines = text.split("\n")
    if len(text) <= inp.LIMIT:
        return lines, [set(range(len(lines)))]
    radius = inp.LIMIT // 2
    pos = 0
    kept = [set(), set()]
    for i, line in enumerate(lines):
        if pos + len(line) <= radius:
            kept[0].add(i)
        if pos >= len(text) - radius:
            kept[1].add(i)
        pos += len(line) + 1
    return lines, kept


def bucket(route, ms):
    need(route in ci.ROUTES)
    return route + ("_slow" if ms >= 180 else "_fast")


def extract(body, text, book, first, last):
    rows = {i: row for i, _, row in ci.logs(body)}
    # Reject an unrelated or sidecar page. Do not skip forward to find a better one.
    need(
        any(
            row
            and row.get("message") in (ci.START, ci.END)
            and ci.frontend_source(row, namespace="boutique")
            and row.get("http.req.id")
            for row in rows.values()
        )
    )
    lines, kept = visible_lines(text)
    need(len(rows) == len(lines))
    items, stats = ci.pairs(body, first, last)
    data = {}
    for p in items:
        if p.ambient:
            stats["background"] = stats.get("background", 0) + 1
            continue
        right = rows[p.stop]
        key = right["http.req.id"]
        need(key not in data and TOKEN.fullmatch(key))
        ms = ci.remediate._completed(right, key, right["session"]).took_ms
        alias = book.get(key, key)
        clean = all(
            alias in lines[i] and word in lines[i]
            for i, word in ((p.index, ci.START), (p.stop, ci.END))
        )
        data[key] = Sample(
            bucket(p.route, ms),
            p.start,
            p.end,
            clean,
            clean and any({p.index, p.stop} <= block for block in kept),
        )
    return data, stats


def replay(ticket, stream, pages, first_batch):
    """Respect the distinct masking order of R374 and R375. Later unseen logs stay raw-only."""
    book = {}
    t.view.ticket(ticket, book)
    for (call, _, r), page in zip(stream[: len(pages)], pages, strict=True):
        n = call["n"]
        need(n == page["号"])
        if not r:
            need(not page.get("回包"))
            continue
        if not first_batch:
            args = inp.clean(h.encode(r["args"]), book)
        text = inp.clean(r["data"], book)
        if first_batch:
            args = inp.clean(h.encode(r["args"]), book)
        need(page["参数"] == args)
        blocks = inp.shorten(text) if text and text != "(no rows)" else []
        need(page.get("回包", []) == blocks)
        yield n, text, book


def timing(p, window):
    a, b = window
    if p.start > p.end:
        return "reversed"
    if a <= p.end <= b:
        return "whole" if a <= p.start else "enter"
    if p.start <= b and p.end > b:
        return "exit" if p.start >= a else "span"
    return "outside"


def cover(samples, window):
    rows = {k: Counter() for k in BINS}
    for p in samples.values():
        key = timing(p, window)
        dest = rows[p.bucket]
        dest[key] += 1
        if window[0] <= p.end <= window[1]:
            dest["completed"] += 1
            if p.kept:
                dest["kept_completed"] += 1
    return {k: dict(v) for k, v in rows.items() if v}


def matches(body, keys):
    return Counter(x for x in TOKEN.findall(body) if x in keys)


def service_row(service, info, stream, samples, cut, shown):
    name, row, window = info or (None, {}, None)
    pages = []
    copies = Counter()
    current = set()
    for call, wire, r in stream:
        cmd = wire["command"]
        if cmd[0] != "logs":
            continue
        if cmd[1] != name:
            if not r and re.fullmatch(
                re.escape(service) + r"-[a-z0-9]+-[a-z0-9]+", cmd[1]
            ):
                pages.append([call["n"], "other_pod_failed"])
            continue
        n = call["n"]
        if not r:
            pages.append([n, "failed"])
        elif not r["data"].strip() or r["data"] == "(no rows)":
            pages.append([n, "empty"])
        else:
            pages.append([n, "body"])
            if service != "frontend" and samples:
                hits = matches(r["data"], samples)
                copies.update(hits)
                if n <= shown:
                    current.update(hits)
    out = {
        "pages": pages,
        "bodies": [
            sum(s == "body" and n <= end for n, s in pages)
            for end in (cut, shown, len(stream))
        ],
        "binding": row.get("bound"),
        "hits": row.get("hits"),
        "periods": row.get("periods"),
        "interval": "aligned"
        if window
        else "misaligned"
        if row.get("endpoints_ms") == cpu.MISALIGNED
        else "missing",
    }
    if service != "frontend":
        out["literal"] = {
            "any": dict(Counter(samples[x].bucket for x in copies)),
            "returned_by_handoff": dict(Counter(samples[x].bucket for x in current)),
            "repeated": sum(v > 1 for v in copies.values()),
            "occurrences": sum(copies.values()),
        }
    if window and row["bound"] and row["periods"] and row["hits"] > 0:
        out["coverage"] = cover(samples, window)
    return out


def audit(k, scene, seat, doc, meta, baseline):
    ticket = read_ticket(scene)
    need(ci.live.checksum(ticket) == (seat / "ticket.sha").read_text())
    raw = h.get(scene / "measure.json")
    stream, _ = t.archive.pods.read(seat)
    first, last = [
        ci.timestamp_ns((scene / f).read_text().strip()) for f in ("since", "until")
    ]
    need(first < last and len(stream) == meta["total"])
    cut = meta["cut"]
    early = k in t.CASES
    pages = doc["base"]["工具查询"] + doc["extra"].get("后续工具查询", [])
    shown = len(pages)
    need(shown == (cut if early else len(stream)))
    table, info = counters(ticket, raw, stream, cut)
    if not early:
        need(table == baseline[k]["rows"])
    names = {name for name, _, _ in info.values()}
    need(
        all(
            w["command"][1] in names
            for _, w, r in stream
            if r and w["command"][0] == "logs"
        )
    )
    step = select(stream, first)
    if early:
        need(step == cut and stream[step - 1][2]["sha"] == meta["raw"])
    samples = stats = None
    for n, text, book in replay(ticket, stream, pages, early):
        if n == step:
            need(stream[n - 1][1]["command"] == ["logs", info["frontend"][0]])
            samples, stats = extract(stream[n - 1][2]["data"], text, book, first, last)
    need((step is None) == (samples is None))
    samples = samples or {}
    counts = {}
    for attr in ("raw", "clean", "kept"):
        counts[attr] = dict(
            Counter(
                p.bucket for p in samples.values() if attr == "raw" or getattr(p, attr)
            )
        )
    services = {
        s: service_row(s, info.get(s), stream, samples, cut, shown) for s in t.SERVICES
    }
    return {
        "cut": cut,
        "shown": shown,
        "total": len(stream),
        "front": step,
        "offset_ms": round(1000 * (raw["observed"] - first / 1e9)),
        "span_ms": round((last - first) / 1e6),
        "receipt": h.digest([c for c, _, _ in stream]),
        "stats": stats,
        "pairs": counts,
        "services": services,
    }


def collect(root):
    docs, meta = t.recover(root)
    need(t.seal(meta, t.stage(docs, meta)) == t.verified())
    more, later = d.materials(root)
    need(d.seal(later, d.stage(more, later)) == d.verified())
    baseline = cpu.verified()
    docs.update(more)
    meta.update(later)
    result = {}
    for k, scene, seat in sources(root):
        need(k in meta and k not in result)
        result[k] = audit(k, scene, seat, docs[k], meta[k], baseline)
    need(result.keys() == meta.keys() and len(result) == 16)
    return {"locks": [t.DIGEST, d.DIGEST], "cases": dict(sorted(result.items()))}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["locks"] == [t.DIGEST, d.DIGEST])
    return data["cases"]
