"""R345. Audit the delivered window counters without reading any diagnoses or grades."""

import re
from collections import Counter

from scripts import quota_signal_input as source
from scripts import relay_input as inp
from scripts import relay_sessions as session

h, need = inp.h, inp.require
DOC = session.DOC.with_name("COUNTER_PAGES.json")
DIGEST = "5b690643d1e607f66a455439178adb95952e7ec5ca154177161abbf7986adc24"
HEADER = "被限流周期占比(窗口)"
SKIP = "〔后续行省略〕"
METRIC = "boutique_pod_metrics"


def fit(head, rows, budget):
    """Keep source order, including negative observations. Charge every delimiter."""
    for n in range(len(rows), -1, -1):
        lines = [head, *rows[:n]]
        if n < len(rows):
            lines.append(SKIP)
        text = "\n".join(lines)
        if len(text) <= budget:
            return text, n
    raise ValueError("not enough room for table heading")


def variants(text, window):
    """Derive the comparison outputs solely from the cleaned tool response."""
    a = inp.shorten(text)
    if len(a) == 1:
        return {"A": a, "B": a, "C": a}
    lines = text.splitlines()
    need(HEADER in lines[2] and lines[-1].startswith("说明"))
    body = lines[4:-1]
    budget = sum(map(len, a))
    b, _ = fit("\n".join(lines[:4]), body, budget)
    head = f"{lines[0]} · 原表说明约{window}秒\n| Pod | {HEADER} |"
    minimal = []
    for line in body:
        cells = line.split("|")
        need(len(cells) == 12 and not cells[0] and not cells[-1])
        minimal.append("|" + cells[1] + "|" + cells[5] + "|")
    c, _ = fit(head, minimal, budget)
    return {"A": a, "B": [b], "C": [c]}


def reading(cell):
    cell = cell.strip()
    if cell == "-":
        return None, None
    match = re.fullmatch(r"(\d+)%\s*[（(](\d+)/(\d+)[）)]", cell)
    need(match)
    pct, n, d = map(int, match.groups())
    need(d > 0 and 0 <= n <= d and pct == round(100 * n / d))
    return n, d


def remains(parts, line, compact=False):
    """Require one uninterrupted Pod-to-window interval, never rejoin cut fragments."""
    cells = line.split("|")
    target = (
        ("|" + cells[1] + "|" + cells[5] + "|")
        if compact
        else "|".join(cells[:6]) + "|"
    )
    return any(HEADER in p for p in parts) and any(target in p for p in parts)


def page(raw, cleaned, expected, issued, turn, window, book):
    rawlines = raw.splitlines()
    lines = cleaned.splitlines()
    need(len(rawlines) == len(lines) and HEADER in rawlines[2])
    reported, _ = inp.trajectory._metric_times(raw)
    need(
        reported
        and inp.trajectory._metric_times(cleaned)[0] == reported
        and len(lines) >= 6
    )
    modes = variants(cleaned, reported)
    budget = sum(len(t) for t in modes["A"])
    size = {a: sum(map(len, p)) for a, p in modes.items()}
    need(max(size.values()) == budget)
    shortened = len(modes["A"]) > 1
    observed = []
    removed = {a: 0 for a in modes}
    seen = set()
    for original, line in zip(rawlines[4:-1], lines[4:-1], strict=True):
        fields = original.split("|")
        need(len(fields) == 12)
        pod = fields[1].strip()
        need(pod not in seen)
        seen.add(pod)
        (service,) = inp.trajectory.services(pod)
        hit, total = reading(fields[5])
        need(remains([raw], original))
        # Reapply the same private alias map before comparing like Pod identities.
        value = inp.clean(original, book)
        clean = remains([line, lines[2]], value)
        present = []
        for a, parts in modes.items():
            minimal = shortened and a == "C"
            visible = remains(parts, value, minimal)
            need(not visible or clean)
            present.append(visible)
            removed[a] += int(not any(value in part for part in parts))
        observed.append([service, hit, total, clean, *present])
    actual = Counter((name, n, d) for name, n, d, *_ in observed)
    pinned = Counter(
        (name, n, d)
        for pos, name, _, n, d, w in expected
        if pos == [issued, turn, turn + 1] and w == window
    )
    need(actual == pinned and observed)
    return {
        "issued": issued,
        "turn": turn,
        "window": window,
        "reported": reported,
        "trimmed": shortened,
        "size": size,
        "rows": observed,
        "incomplete_full_rows": removed,
        "sign": {a: h.digest(parts) for a, parts in modes.items()},
    }


def capture(raw, expected, meta):
    """Reconstruct aliases in delivery order. Bind even nonmetric pages to R344."""
    intro, early, full, cut, stop = inp.pages(raw)
    need(
        (cut, stop) == (meta["cut"], meta["stop"]) and h.digest(intro) == meta["ticket"]
    )
    need(
        h.digest(early) == meta["early"]["digest"]
        and h.digest(full) == meta["full"]["digest"]
    )
    history = inp.source.source.seal.messages(raw)
    calls = [
        req
        for m in history
        if m["role"] == "assistant"
        for req in m.get("tool_calls") or []
    ]
    saved = {x["tool_call_id"]: x for x in raw["tool_calls"]}
    book = {}
    for text in inp.ticket(raw, history).values():
        if isinstance(text, str):
            inp.clean(text, book)
    pages = []
    for item in full:
        issued = item["号"]
        call = saved[calls[issued - 1]["id"]]
        result = call["result"]
        need(item["参数"] == inp.clean(h.encode(result["params"]), book))
        if item["状态"] != "returned":
            need(item["工具"] != METRIC)
            continue
        body = inp.clean(result["data"], book)
        need(inp.shorten(body) == item["回包"])
        if item["工具"] == METRIC:
            window = result["params"]["window_seconds"]
            pages.append(
                page(
                    result["data"],
                    body,
                    expected,
                    issued,
                    item["批"],
                    window,
                    book.copy(),
                )
            )
    need(sum(len(x["rows"]) for x in pages) == len(expected))
    return {"cut": cut, "pages": pages}


def collect():
    plan = session.verified()
    references = source.verified()
    cases = {}
    for _, group in source.priority.inputs():
        for name, raw in group:
            need(name not in cases)
            cases[name] = capture(
                raw, references[name]["readings"], plan["pages"][name]
            )
    need(references.keys() == cases.keys() == plan["pages"].keys())
    return {
        "reference": source.DIGEST,
        "plan": session.DIGEST,
        "records": dict(sorted(cases.items())),
    }


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["reference"] == source.DIGEST
        and doc["plan"] == session.DIGEST
    )
    return doc["records"]
