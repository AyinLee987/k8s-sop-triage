"""R347. Reformat only the returned ReplicaSet page, without using the ticket or grade."""

import json

from scripts import version_pages as source

q, inp, need, h = source.q, source.inp, source.need, source.h
DOC = source.DOC.with_name("COLUMN_PAGES.json")
DIGEST = "97be5c14755621a6c0fe3b08dbcc48fcfdba4464dd9b590903f139f2fa32d740"

HEADER = "ReplicaSet|修订|创建UTC秒|副本口径|副本数|server上限m\n- 表示未取到，? 表示无法解析"
NAMES = ("rev", "created", "basis", "copies", "limit")
SKIP = "〔余项省略〕"
COMPACT = "ReplicaSet 返回项"
VARIANTS = ("C", "D", "E")


def render(name, fields):
    need("|" not in name and "\n" not in name)
    return "|".join(
        [name] + [str(fields[key]) if fields[key] is not None else "-" for key in NAMES]
    )


def parse(line):
    name, *cells = line.split("|")
    need(name and len(cells) == len(NAMES))
    fields = {}
    for key, value in zip(NAMES, cells, strict=True):
        if value == "-":
            fields[key] = None
        elif key == "basis":
            need(value in ("spec", "status"))
            fields[key] = value
        else:
            fields[key] = int(value)
    return name, fields


def pack(header, lines, budget):
    need(all("\n" not in line and line != SKIP for line in lines))
    for n in range(len(lines), -1, -1):
        doc = "\n".join([header, *lines[:n], *([SKIP] if n < len(lines) else [])])
        if len(doc) <= budget:
            return doc, n
    need(len(SKIP) <= budget)
    return SKIP, 0


def intersects(parts, text, start, end):
    need(0 <= start < end <= len(text) and parts == inp.shorten(text))
    return len(parts) == 1 or start < len(parts[0]) or end > len(text) - len(parts[-1])


def make_lines(body, edited, query, selected):
    lookup = {(a, b): (idx, s) for idx, a, b, _, _, s in selected}
    need(len(lookup) == len(selected))
    rows = []
    lines = {k: [] for k in VARIANTS}
    for (a, b, x), (c, d, y) in zip(
        source.objects(body), source.objects(edited), strict=True
    ):
        need((a, b) == (c, d))
        lines["E"].append(
            json.dumps(y, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        )
        if (a, b) not in lookup:
            need(x == y)
            rows.append(None)
            for k in ("C", "D"):
                lines[k].append("?")
            continue
        idx, service = lookup.pop((a, b))
        fields = q.fields(x, query)
        need(q.fields(y, query) == fields)
        values = {}
        for mode, obj in [("C", x), ("D", y)]:
            name = obj.get("name") or obj["rs"]
            values[mode] = name
            lines[mode].append(render(name, fields))
        rows.append((idx, a, b, service, fields, values))
    need(not lookup)
    return lines, rows


def project(body, edited, query, selected):
    """Emit visible row positions and version tokens only after reading each printed line."""
    base = inp.shorten(body)
    budget = sum(map(len, base))
    need(len(body) == len(edited) and sum(map(len, inp.shorten(edited))) == budget)
    lines, rows = make_lines(body, edited, query, selected)
    keep = {}
    sizes = {}
    signatures = {}
    clipped = {}
    counts = {}
    for mode in VARIANTS:
        head = COMPACT if mode == "E" else HEADER
        shown, n = pack(head, lines[mode], budget)
        sizes[mode] = len(shown)
        signatures[mode] = h.digest(shown)
        clipped[mode] = len(rows) - n
        counts[mode] = 0
        keep[mode] = {}
        if shown == SKIP:
            need(n == 0)
            continue
        need(shown.startswith(head) and (n == len(rows) or shown.endswith(SKIP)))
        printed = shown[len(head) :].split("\n")[1:]
        need(printed == lines[mode][:n] + ([SKIP] if n < len(rows) else []))
        for row, line in zip(rows[:n], printed[:n], strict=True):
            if row is None:
                continue
            idx, a, b, svc, fields, values = row
            if mode == "E":
                obj = json.loads(line)
                name = obj.get("name") or obj["rs"]
                recovered = q.fields(obj, query)
            else:
                name, recovered = parse(line)
            need(values["C" if mode == "C" else "D"] == name and fields == recovered)
            token = source.link(name, svc, False)
            need(token)
            keep[mode][idx] = token
            counts[mode] += 1
    flags = {}
    for row in rows:
        if row is None:
            continue
        idx, a, b, svc, fields, names = row
        shared = source.link(names["D"], svc, False)
        need(type(shared) is int and shared > 0)
        flags[idx] = (
            source.intact(base, body, a, b),
            intersects(base, body, a, b),
            shared,
            [keep[m].get(idx) for m in VARIANTS],
        )
    summary = {
        "budget": budget,
        "chars": sizes,
        "digest": signatures,
        "kept": counts,
        "omitted": clipped,
        "eligible": len(flags),
        "other": len(rows) - len(flags),
    }
    return flags, summary


def capture(raw, ref, plan, frozen):
    pages = []
    rs = [None] * len(ref["rs"])

    def visit(issued, body, edited, query, selected):
        flags, summary = project(body, edited, query, selected)
        pages.append({"issued": issued, **summary})
        for i, (full, partial, key, shown) in flags.items():
            x, a, b = frozen["rs"][i]
            need(x and full == (a is not None) and b == (key if full else None))
            c, d, e = shown
            need(
                (c is None or type(c) is str) and d in {None, key} and e in {None, key}
            )
            need(rs[i] is None)
            rs[i] = [
                a,
                b,
                x if c is not None else None,
                d,
                e,
                x if partial else None,
                key if partial else None,
            ]

    actual = source.capture(raw, ref, plan, visit_versions=visit)
    need(actual == frozen and all(rs))
    readings = [[a, b, a, b, b, a, b] for _, a, b in actual["readings"]]
    return {"cut": actual["cut"], "pages": pages, "rs": rs, "readings": readings}


def collect():
    plan = source.table.session.verified()
    reference = q.verified()
    prior = source.verified()
    records = {}
    for _, group in q.priority.inputs():
        for k, raw in group:
            need(k not in records)
            records[k] = capture(raw, reference[k], plan["pages"][k], prior[k])
    need(reference.keys() == prior.keys() == records.keys())
    return {"source": source.DIGEST, "records": dict(sorted(records.items()))}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["source"] == source.DIGEST)
    return obj["records"]
