"""R346. Test direct template keys in the two R344 handoff excerpts, without labels."""

import json
import re
from collections import defaultdict
from string import ascii_letters

from scripts import counter_pages as table

q, inp, h, need = table.source, table.inp, table.h, table.need
DOC = table.DOC.with_name("VERSION_PAGES.json")
DIGEST = "bbad4aee7cdb2d011a522f5a57edb592a1b19c2a87e89064af86ab4f590c1205"


def objects(text):
    """Locate complete result objects at their own offsets, even when repeated."""
    start = re.search(r'"results"\s*:\s*\[', text)
    need(start)
    pos = start.end()
    depth = 1
    decoder = json.JSONDecoder()
    got = []
    while depth:
        c = text[pos]
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
        elif c not in " \r\n\t,":
            obj, end = decoder.raw_decode(text, pos)
            got.append((pos, end, obj))
            pos = end
            continue
        pos += 1
    expected = []
    for row in json.loads(text)["results"]:
        expected.extend(row if type(row) is list else [row])
    need([obj for _, _, obj in got] == expected)
    return got


def intact(parts, text, start, end):
    need(0 <= start < end <= len(text) and inp.shorten(text) == parts)
    return (
        len(parts) == 1 or end <= len(parts[0]) or start >= len(text) - len(parts[-1])
    )


def change(text, changes):
    chunks = []
    end = 0
    for start, before, after in changes:
        need(
            len(before) == len(after)
            and end <= start
            and text.startswith(before, start)
        )
        chunks.extend([text[end:start], after])
        end = start + len(before)
    return "".join([*chunks, text[end:]])


class Names:
    """One lab namespace and one report. Only the current raw name is an input."""

    def __init__(self):
        self.seen = defaultdict(dict)
        self.pods = defaultdict(dict)

    def rename(self, name, displayed, pod):
        parent = name.rsplit("-", 1)[0] if pod else name
        match = q.RS.fullmatch(parent)
        need(match and match[1] in q.SERVICES)
        service = match[1]
        prefix = service + "-"
        need(displayed.startswith(prefix))
        book = self.seen[service]
        v = book.setdefault(parent, len(book))
        if v >= len(ascii_letters):
            return displayed
        label = prefix + "[" + ascii_letters[v] + "]"
        if pod:
            need(re.fullmatch(re.escape(parent) + r"-[a-z0-9]{5}", name))
            instances = self.pods[parent]
            n = instances.setdefault(name, len(instances))
            if n >= len(ascii_letters):
                return displayed
            label += "-" + ascii_letters[n]
        if len(label) > len(displayed):
            return displayed
        return label.ljust(len(displayed), "_")


def link(name, service, pod):
    """Read the displayed version field independently of the replacement map."""
    prefix = re.escape(service + "-")
    tail = r"-[A-Za-z]" if pod else ""
    key = re.fullmatch(prefix + r"\[([A-Za-z])\]" + tail + "_*", name)
    if key:
        return ascii_letters.index(key[1]) + 1
    raw = re.fullmatch(
        prefix + r"([a-z0-9]{8,10})" + (r"-[a-z0-9]{5}" if pod else ""), name
    )
    if not raw:
        return 0
    # Preserve equality without publishing a name. The caller remaps these keys locally.
    return raw[1]


def version_spans(raw, body, book, query):
    for (i, j, x), (a, b, y) in zip(objects(raw), objects(body), strict=True):
        if not isinstance(x, dict):
            continue
        key = "name" if x.get("name") else "rs"
        name = x.get(key)
        valid = q.RS.fullmatch(name or "")
        if not valid or valid[1] not in q.SERVICES:
            continue
        need(inp.clean(raw[i:j], book.copy()) == body[a:b])
        need(q.fields(x, query) == q.fields(y, query))
        item = re.search(
            r'"' + key + r'"\s*:\s*"(' + re.escape(y[key]) + r')"', body[a:b]
        )
        need(item and name == y[key])
        yield a, b, a + item.start(1), name, y[key], valid[1], None


def metric_spans(raw, body, book, query=None):
    lines = body.splitlines(keepends=True)
    need(table.HEADER in lines[2] and len(body) == sum(map(len, lines)))
    pos = sum(map(len, lines[:4]))
    for before, after in zip(raw.splitlines()[4:-1], lines[4:-1], strict=True):
        src = before.split("|")
        cells = after.split("|")
        pod = src[1].strip()
        (service,) = inp.trajectory.services(pod)
        shown = cells[1].strip()
        need(inp.clean(before, book.copy()) == after.rstrip("\n"))
        need(len(cells) == 12 and cells[5] == src[5] and cells[0] == "")
        end = pos + len("|".join(cells[:6]) + "|")
        yield (
            pos,
            end,
            pos + after.index(shown),
            pod,
            shown,
            service,
            table.reading(cells[5]),
        )
        pos += len(after)


def capture(raw, ref, plan, *, visit_versions=None, visit_metric=None):
    intro, early, full, cut, stop = inp.pages(raw)
    need(
        [cut, stop] == [plan["cut"], plan["stop"]] and h.digest(intro) == plan["ticket"]
    )
    need(
        h.digest(early) == plan["early"]["digest"]
        and h.digest(full) == plan["full"]["digest"]
    )
    need(q.collect(raw) == ref)
    history = inp.source.source.seal.messages(raw)
    calls = [
        r
        for m in history
        if m["role"] == "assistant"
        for r in m.get("tool_calls") or []
    ]
    ids = [r["id"] for r in calls]
    saved = {x["tool_call_id"]: x["result"] for x in raw["tool_calls"]}
    names = Names()
    original = {}
    raw_keys = {}
    record = {"cut": cut, "sign": [], "excluded": []}
    slots = defaultdict(list)
    for kind in ("rs", "readings"):
        record[kind] = [None] * len(ref[kind])
        for i, row in enumerate(ref[kind]):
            slots[kind, row[0][0], row[1]].append(i)
    book = {}
    for v in inp.ticket(raw, history).values():
        if isinstance(v, str):
            inp.clean(v, book)
    for item in full:
        issued = item["号"]
        r = saved[ids[issued - 1]]
        need(item["参数"] == inp.clean(h.encode(r["params"]), book))
        if item["状态"] != "returned":
            continue
        text = r["data"]
        body = inp.clean(text, book)
        parts = item["回包"]
        need(parts == inp.shorten(body))
        pod = item["工具"] == table.METRIC
        if not pod and not (
            item["工具"] == "kubernetes_jq_query"
            and r["params"].get("kind") == "replicasets"
        ):
            continue
        kind = "readings" if pod else "rs"
        spans = metric_spans if pod else version_spans
        if not pod:
            need(r["params"]["namespace"] == "boutique")
            req = calls[issued - 1]
            args = q.base.tr._arguments(req)
            if args is None:
                keys = [
                    k
                    for k, _ in json.loads(
                        req["function"]["arguments"], object_pairs_hook=list
                    )
                ]
                need(
                    keys.count("jq_expr") == 2
                    and not any(k[0] == kind and k[1] == issued for k in slots)
                )
                record["excluded"].append(
                    [issued, "duplicate_query", len(objects(body))]
                )
                continue
            need(args.get("kind") == "replicasets")
        edits = []
        selected = []
        query = None if pod else args["jq_expr"]
        for a, b, start, name, shown, service, counts in spans(text, body, book, query):
            i = slots[kind, issued, service].pop(0)
            row = ref[kind][i]
            need(row[0] == [issued, item["批"], item["批"] + 1] and row[2])
            if pod:
                need(tuple(row[3:5]) == counts)
            parent = name.rsplit("-", 1)[0] if pod else name
            need(original.setdefault(parent, row[2]) == row[2])
            shared = names.rename(name, shown, pod)
            edits.append((start, shown, shared))
            selected.append((i, a, b, start, len(shown), service))
        edited = change(body, edits)
        alt = inp.shorten(edited)
        need(list(map(len, alt)) == list(map(len, parts)))
        record["sign"].append([issued, h.digest(parts), h.digest(alt)])
        for i, a, b, start, width, service in selected:
            visible = intact(parts, body, a, b)
            need(
                visible == intact(alt, edited, a, b) and a <= start < start + width <= b
            )
            if pod:
                need(any(table.HEADER in p for p in parts))
            values = []
            for doc in [body, edited]:
                key = link(doc[start : start + width], service, pod)
                if type(key) is str:
                    key = raw_keys.setdefault(
                        (service, key), len(ascii_letters) + 1 + len(raw_keys)
                    )
                values.append(key)
            x, y = values
            record[kind][i] = [x, x if visible else None, y if visible else None]
        if not pod and visit_versions is not None:
            visit_versions(issued, body, edited, query, selected)
        if pod and visit_metric is not None:
            visit_metric(issued, parts, alt)
    need(len(set(original.values())) == len(original) and not any(slots.values()))
    return record


def collect():
    plan = table.session.verified()
    references = q.verified()
    cases = {}
    for _, group in q.priority.inputs():
        for k, raw in group:
            need(k not in cases)
            cases[k] = capture(raw, references[k], plan["pages"][k])
    need(cases.keys() == references.keys() == plan["pages"].keys())
    return {
        "reference": q.DIGEST,
        "plan": table.session.DIGEST,
        "records": dict(sorted(cases.items())),
    }


def verified():
    item = h.get(DOC)
    need(
        h.digest(item) == DIGEST
        and item["reference"] == q.DIGEST
        and item["plan"] == table.session.DIGEST
    )
    return item["records"]
