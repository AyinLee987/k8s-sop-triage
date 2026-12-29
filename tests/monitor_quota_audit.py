"""Bind R230 blind annotations to both their numeric source and their original report."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import monitor_claim_blind as blind

from scripts import history_holmes as archive
from scripts import log_source_claims as log_claims
from scripts import monitor_quota_link as score
from triage import cfs_citations, holmes_io

h, need, prior = score.h, score.need, score.legacy


def audit_formal():
    mapped = {}
    expected = {}
    errors = []
    for x in prior.read():
        position = int(x["paper"]), int(x["turn"]), int(x["start"])
        expected[position] = x
    for r in prior.original():
        i, name = int(r["paper"]), r["case"]
        raw = holmes_io.read_response(archive.ROOT / "v4-learn-S0" / (name + ".json"))
        messages = log_claims.prose(holmes_io.evidence_history(raw))
        need(h.digest(messages) == r["prose_hash"])
        for turn, text in messages.items():
            for point in prior.scan(text):
                key = i, int(turn), point.start
                need(key in expected and key not in mapped)
                mapped[key] = point
            for key, ref in expected.items():
                if (i, int(turn)) != key[:2]:
                    continue
                start, end = key[2], key[2] + len(ref["ms"])
                need(
                    text[start:end] == ref["ms"]
                    and h.digest(text[int(ref["from"]) : end]) == ref["anchor"]
                )
                need((key in mapped) == (ref["found"] == "1"))
                if key in mapped:
                    need(
                        mapped[key].limit_m == int(ref["m"])
                        and str(mapped[key].claimed_ms) == ref["ms"]
                    )
                if score.mismatch(int(ref["m"]), 100, float(ref["ms"])):
                    errors.append((name, text.count("\n", 0, start) + 1, raw))
    need(len(errors) == 1 and len(mapped) == 2)
    return errors[0]


def confirm(item, lines):
    service, limit, ms = item["service"], item["m"], item["ms"]
    x, y = item["limit_line"], item["line"]
    need(type(x) is int and type(y) is int and 1 <= x <= y <= len(lines))
    need(
        type(item["retained"]) is bool
        and service in ("frontend", "cartservice", "currencyservice")
    )
    for n, ref, value, unit in [
        (x, "limit_quote", limit, r"m(?!s)"),
        (y, "quote", ms, "ms"),
    ]:
        quote = item[ref]
        need(quote and quote in lines[n - 1])
        need(
            re.search(
                r"(?<![\d.])" + re.escape(f"{value:g}") + r"\s*" + unit,
                quote,
                re.IGNORECASE,
            )
        )
    need(
        item["period"] == 100
        and any("100ms" in line.replace(" ", "") for line in lines[:y])
    )
    return [
        service,
        limit,
        item["period"],
        ms,
        x,
        y,
        item["retained"],
        score.scope(lines, x, y, item["period"]),
    ]


def read(base, panel, docs):
    path = base / panel
    tags = blind.mapping(docs, panel)
    readings = {}
    for line in (path / "readings.jsonl").read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        key = row["id"]
        name = tags[key]
        report = (path / (key + ".txt")).read_text(encoding="utf8")
        need(name not in readings and report == docs[name])
        lines = [s[4:] for s in report.splitlines()]
        claims = [confirm(item, lines) for item in row["items"]]
        need(all(type(i) is int and 1 <= i <= len(lines) for i in row["unclear"]))
        readings[name] = sorted(claims, key=lambda r: (r[5], r[1], r[3]))
    need(readings.keys() == docs.keys())
    return readings


def counters(raw, service):
    pages = cfs_citations._pages(raw, cfs_citations.trajectory.review(raw))
    rows = [
        [pos["issued"], row["throttled_periods"], row["periods"]]
        for row, _, pos in pages
        if row["service"] == service
    ]
    need(rows and all(0 < x <= y for _, x, y in rows))
    return {"service": service, "rows": rows}


def audit(base):
    docs = blind.corpus()
    a, b = (read(base, panel, docs) for panel in "AB")
    need(a == b)
    name, line, source = audit_formal()
    out = {
        "legacy": prior.audit(prior.read()),
        "old_error": name,
        "old_line": line,
        "pilot": {},
        "counters": {name: counters(source, "frontend")},
    }
    for name, raw in blind.pilot.verified():
        msg = holmes_io.evidence_history(raw)[-1]["content"]
        hits = [
            [msg.count("\n", 0, c.start) + 1, c.limit_m, 100, float(c.claimed_ms)]
            for c in prior.scan(msg)
        ]
        out["pilot"][name] = {"readings": a[name], "hits": hits}
        wrong = {item[0] for item in a[name] if score.mismatch(*item[1:4])}
        if wrong:
            need(len(wrong) == 1)
            out["counters"][name] = counters(raw, next(iter(wrong)))
    return out


if __name__ == "__main__":
    need(len(sys.argv) == 2)
    data = audit(Path(sys.argv[1]))
    need(data == h.get(score.DOC))
    print(h.encode(score.check(data)))
