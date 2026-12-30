"""R299. Compare order assertions in archived advice, with no new diagnosis runs."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from random import Random

from scripts import mixed_exclusion_score as mixed

m = mixed.m
p = m.prev
h, need = mixed.h, mixed.need
SEED = 2026123299
DOC = Path(__file__).resolve().parents[1] / "docs" / "REVIEW_SHIPPING_ORDER.json"
DIGEST = "1f8646070ea90076ddcd9aa056dbb769860db43d0a5ceb301547f9ee6f987255"
FIELDS = ("gap", "request")
METHODS = (
    r"GetQuote|运费报价|运费估算|查询运费|运费查询|获取运费|询价|报价",
    r"ShipOrder|发货|发运|出货|发出货物|创建运单",
)
PAID = r"支付|付款|扣款|扣费|Charge|payment|付费"


def screen(card):
    text = "\n".join(card[k] for k in FIELDS)
    return "".join(
        "1" if re.search(pattern, text, re.IGNORECASE) else "0"
        for pattern in (*METHODS, PAID)
    )


def roster(early, late):
    items = [
        ["297", j, i]
        for j, row in sorted(early["rows"].items())
        for i in range(1, len(row["marks"]) + 1)
    ]
    need(len(items) == 116)
    items.extend(["298", j, 1] for j in sorted(late["blind"].values()))
    Random(SEED).shuffle(items)
    ids = {h.digest(["audit", SEED, i])[:9]: v for i, v in enumerate(items)}
    need(len(ids) == 173 and len(set(map(tuple, ids.values()))) == 173)
    return ids


def build(root, *, create=False):
    early, raw = p.u.collect(root)
    need({**early, "summary": p.derive(early)} == p.check())
    late = mixed.recover(root)
    need(late == mixed.check())
    saved = h.get(root / "mixed298" / "blind.json")
    cards = {j: saved[k] for k, j in late["blind"].items()}
    match = roster(early, late)
    deck = {}
    for code, (when, j, i) in match.items():
        if when == "297":
            rec = raw[tuple(early["jobs"][j])]["warnings"][i - 1]
        else:
            rec = cards[j]
        deck[code] = {field: m.q.mask(rec[field]) for field in FIELDS}
        h.safe(h.encode(deck[code]))
    folder = root / "order299"
    if create:
        folder.mkdir()
        h.put(folder / "deck.json", deck)
    need(deck == h.get(folder / "deck.json"))
    need(sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) < 2 * 1024**2)
    return match, deck


DECK = "984eaf5eb6940bd94f31860d17e50e76d2a1a153cec2c982b3acb11bdf3f626c"


def tag(pair):
    """Two characters in GetQuote / ShipOrder order, relative to successful payment."""
    need(
        len(pair) == 2
        and all(type(s) is str and re.fullmatch("[nbuam]{2}", s) for s in pair)
    )
    if pair[0] != pair[1]:
        return "disputed"
    quote, ship = pair[0]
    if quote in "am" or ship in "bm":
        return "conflict"
    if quote == "b" or ship == "a":
        return "compatible"
    return "absent" if pair[0] == "nn" else "unclear"


def witness(deck):
    src = m.q.mask(m.q.holmes()["FL04-r3"][0])
    record = h.get(m.a.DOC)["papers"]["FL04-r3"]
    need(h.digest(src) == record["sha"])
    lines = src.splitlines(keepends=True)

    def where(n):
        start = sum(map(len, lines[: n - 1]))
        return [start, start + len(lines[n - 1].rstrip("\r\n"))]

    hits = [
        [list(x.span()) for x in re.finditer(pattern, src, re.IGNORECASE)]
        for pattern in METHODS
    ]
    need(hits == [[[2365, 2373], [2555, 2563]], [[2566, 2575]]])
    need(
        "下游及次数" in lines[32] and "ShipOrder" in lines[38] and "Charge" in lines[38]
    )
    gap = deck["e27ffdb0d"]["gap"]
    fragment = gap.split("，", 1)[0]
    need(fragment == "下单时 GetQuote 和 ShipOrder 都在支付成功前调用")
    return {
        "source_turn": record["turn"],
        "report_lines": {str(n): where(n) for n in [33, 39, 42, 81]},
        "method_hits": hits,
        "given_span": m.selection()["FL04-r3"]["span"],
        "review_field": "gap",
        "review_span": [0, len(fragment)],
        "review_sha": h.digest(fragment),
    }


def derive(data):
    early, late = p.check(), mixed.check()
    match = roster(early, late)
    need(data["deck"] == DECK and data["match"] == match)
    panels = data["panels"]
    need(len(panels) == 2 and all(panel.keys() == match.keys() for panel in panels))
    need(data["terms"].keys() == match.keys())
    voted = {
        j: all(panel[k] == "11" for panel in late["panels"])
        for k, j in late["blind"].items()
    }
    stats = {}
    sources = set()
    contradictions = []
    reports = set()
    for code, (when, j, i) in match.items():
        origin = (early if when == "297" else late)["jobs"][j][0]
        sources.add(origin)
        counts = stats.setdefault(when, Counter())
        counts["total"] += 1
        bits = data["terms"][code]
        need(re.fullmatch("[01]{3}", bits))
        screened = bits[:2] != "00" and bits[2] == "1"
        counts["screened"] += screened
        labels = [panel[code] for panel in panels]
        result = tag(labels)
        counts[result] += 1
        counts["mentions_or_screen"] += screened or result != "absent"
        if when == "298":
            counts["passed"] += voted[j]
        if result == "conflict":
            contradictions.append(code)
            reports.add(origin)
            counts["also_screened"] += screened
            if when == "298":
                counts["also_passed"] += voted[j]
    return {
        "batches": {k: dict(v) for k, v in stats.items()},
        "sources": len(sources),
        "conflicts": contradictions,
        "conflict_reports": len(reports),
    }


def recover(root):
    match, deck = build(root)
    panels = [h.get(root / "order299" / (side + ".json")) for side in ("east", "west")]
    data = {
        "deck": h.digest(deck),
        "match": match,
        "terms": {k: screen(v) for k, v in deck.items()},
        "panels": panels,
    }
    data["summary"] = derive(data)
    need(
        data["summary"]["conflicts"] == ["e27ffdb0d"]
        and match["e27ffdb0d"] == ["298", "039", 1]
    )
    data["witness"] = witness(deck)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["summary"] == derive(data))
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]))
