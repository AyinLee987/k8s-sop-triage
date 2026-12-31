"""R349. Check direct, named container assignments in version pages. No label lookup."""

import re
from collections import Counter

from scripts import column_origin as origin
from scripts import column_pages as cols
from scripts import config_key_history as keys

h, need, src = cols.h, cols.need, cols.source
DOC = cols.DOC.with_name("CONFIG_WINDOW.json")
DIGEST = "421e475be3e8379d9a484138bce1a2ce37a8dfaf4fb07109c9bb86e2c7e4a0c9"
ALLOWED = {
    n: i
    for i, n in enumerate(keys.NAMES)
    if n.endswith("_ADDR") or n == "EXTRA_LATENCY"
}
EACH = origin.EACH


def assignments(container):
    """Return only explicit literal values. Never inspect a reference as a value."""
    for key in ("env", "e"):
        env = container.get(key)
        if type(env) is not list:
            continue
        for entry in env:
            if type(entry) is str and "=" in entry:
                name, _, value = entry.partition("=")
                pair = ("name", "value")
            elif type(entry) is dict and "valueFrom" not in entry:
                a = next((k for k in ("name", "n", "k") if k in entry), None)
                b = next((k for k in ("value", "v") if k in entry), None)
                if not a or not b:
                    continue
                name, value, pair = entry[a], entry[b], (a, b)
            else:
                continue
            if (
                type(name) is str
                and name in ALLOWED
                and type(value) is str
                and value.strip()
            ):
                yield name, value, (key, EACH), pair


def projection(query):
    # For a returned element only, optional iteration has the same leaf path.
    normalized = query.replace(r'"\(.name)=\(.value)"', "{name,value}")
    normalized = re.sub(r"\.env\s*\[\]\s*\?", ".env[]", normalized)
    normalized = re.sub(r"\(\s*\.env\s*//\s*\[\]\s*\)", ".env", normalized)
    # A returned literal in env exists before the [] fallback. Deleting only the
    # sibling reference leaves the assigned value, key and container name intact.
    normalized = re.sub(
        r"\.env\s*//\s*\[\]\s*\|\s*map\(\{\s*name\s*,\s*value\s*\}\)",
        ".env|map({name,value})",
        normalized,
    )
    normalized = re.sub(
        r"\(\s*\.spec\.template\.spec\s*\|\s*del\(\.containers\[\]\.env\[\]\??\.valueFrom\)\s*\)",
        ".spec.template.spec",
        normalized,
    )
    try:
        return origin._projection(normalized)
    except (ValueError, RecursionError):
        return []


def candidates(item):
    for prefix in (
        (),
        ("spec",),
        ("template",),
        ("spec", "spec"),
        ("template", "spec"),
    ):
        obj = item
        for field in prefix:
            obj = obj.get(field) if type(obj) is dict else None
        if not isinstance(obj, dict):
            continue
        for field in ("containers", "res", "img", "env"):
            items = obj.get(field)
            if type(items) is list:
                for c in items:
                    if type(c) is dict:
                        yield prefix + (field, EACH), c


def inspect(item, stages, stats):
    """A recognized pair must resolve to the same ReplicaSet, container, and env entry."""
    key = "name" if item.get("name") else "rs"
    if "env" in item and type(item["env"]) is list:
        n = sum(1 for _ in assignments(item))
        if n:
            stats["unbound"] += n
    for path, c in candidates(item):
        label = next((k for k in ("name", "c", "n") if c.get(k)), None)
        for env, value, parent, pair in assignments(c):
            if not label or type(c[label]) is not str:
                stats["unbound"] += 1
                continue
            if (
                not stages
                or not origin._source(stages, (key,), ("metadata", "name"))
                or not origin._source(
                    stages, path + (label,), origin.SERVER + ("name",)
                )
            ):
                stats["unproved"] += 1
                continue
            if not all(
                origin._source(
                    stages,
                    path + parent + (actual,),
                    origin.SERVER + ("env", EACH, expected),
                )
                for actual, expected in zip(pair, ("name", "value"), strict=True)
            ):
                stats["unproved"] += 1
                continue
            yield c[label], env, value


def fallback(query, body):
    return bool(keys.ENV.search(query) or keys.ENV.search(body))


def alternatives(body, env, value):
    """Co-occurrence is a possible substitute only. A key-value pair is not inferred."""
    hits = []
    for page in body:
        for section in page["回包"]:
            k = env in section
            v = value in section
            if k or v:
                hits.append(
                    (page["号"], "both" if k and v else "key" if k else "value")
                )
    return sorted({(n, mode) for n, mode in hits})


def fragments(body, a, b, env, value):
    parts = src.inp.shorten(body)
    if len(parts) == 1:
        return "both" if env in body[a:b] and value in body[a:b] else "unknown"
    start = len(body) - len(parts[-1])
    bits = [body[a : min(len(parts[0]), b)], body[max(a, start) : b]]
    if any(env in t and value in t for t in bits):
        return "both"
    if any(value in t for t in bits):
        return "value"
    if any(env in t for t in bits):
        return "key"
    return "neither"


def capture(raw, ref, meta, frozen, columns):
    _, _, full, cut, _ = src.inp.pages(raw)
    history = src.inp.source.source.seal.messages(raw)
    ids = [
        r["id"]
        for m in history
        if m["role"] == "assistant"
        for r in m.get("tool_calls") or []
    ]
    saved = {r["tool_call_id"]: r["result"] for r in raw["tool_calls"]}
    stored = {p["issued"]: p for p in columns["pages"]}
    fall = []
    cells = {}
    identities = {}
    stats = {}
    byturn = {p["号"]: p["批"] for p in full}

    def visit(i, body, edited, query, selected):
        base = stored[i]
        if fallback(query, body):
            fall.append(i)
        lines, allrows = cols.make_lines(body, edited, query, selected)
        display, n = cols.pack(cols.HEADER, lines["D"], base["budget"])
        need(n == len(allrows) and h.digest(display) == base["digest"]["D"])
        A = src.inp.shorten(body)
        B = src.inp.shorten(edited)
        need(sum(map(len, B)) == sum(map(len, A)) == base["budget"])
        orig = saved[ids[i - 1]]["data"]
        old = src.objects(orig)
        stages = projection(query)
        stats[i] = Counter()
        for (_, _, x), (left, right, y), row in zip(
            old, src.objects(body), allrows, strict=True
        ):
            if not row:
                stats[i]["unsupported_object"] += 1
                continue
            idx, a, b, _, _, _ = row
            need((a, b) == (left, right))
            r = ref["rs"][idx]
            actual = list(inspect(x, stages, stats[i]))
            kept = set(inspect(y, stages, Counter()))
            for c, env, value in actual:
                identity = (r[1], r[2], c, env, value)
                number = identities.setdefault(identity, len(identities) + 1)
                item = cells.setdefault(
                    number,
                    {
                        "service": r[1],
                        "version": r[2],
                        "key": ALLOWED[env],
                        "events": [],
                    },
                )
                clean = (c, env, value) in kept
                visible = clean and src.intact(A, body, a, b)
                same = clean and src.intact(B, edited, a, b)
                need(same == visible and env not in display)
                item["events"].append(
                    [
                        i,
                        clean,
                        visible,
                        same and i in fall,
                        fragments(body, a, b, env, value),
                    ]
                )

    need(
        src.capture(raw, ref, meta, visit_versions=visit) == frozen
        and stored.keys() == stats.keys()
    )
    remaining = [p for p in full if p["号"] not in stored and p["状态"] == "returned"]
    private = {}
    for (service, _, container, env, value), num in identities.items():
        private[num] = (service, container, env, value)
        cells[num]["possible"] = [list(v) for v in alternatives(remaining, env, value)]
    used = stored.keys() | {n for item in cells.values() for n, _ in item["possible"]}
    return {
        "cut": cut,
        "turns": {str(i): byturn[i] for i in sorted(used)},
        "fallback": fall,
        "unknown": {str(i): dict(v) for i, v in stats.items() if v},
        "cells": {str(i): x for i, x in cells.items()},
    }, private


def collect():
    plan = src.table.session.verified()
    refs = src.q.verified()
    prior = src.verified()
    projection = cols.verified()
    records = {}
    private = {}
    for _, items in src.q.priority.inputs():
        for k, raw in items:
            need(k not in records)
            records[k], private[k] = capture(
                raw, refs[k], plan["pages"][k], prior[k], projection[k]
            )
    need(records.keys() == projection.keys() == refs.keys())
    return {"columns": cols.DIGEST, "records": dict(sorted(records.items()))}, private


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and doc["columns"] == cols.DIGEST)
    return doc["records"]
