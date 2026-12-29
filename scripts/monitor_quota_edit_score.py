"""R231. Exact report repair versus silence, partial work and unintended changes."""

from __future__ import annotations

import argparse
from collections import Counter
from decimal import Decimal
from pathlib import Path

from scripts import monitor_quota_edit as e

h, need = e.h, e.need
DOC = e.quota.gap.trial.ROOT / "MONITOR_QUOTA_EDIT.json"
DIGEST = "a5f58450dd60d00243f93c4bf7811994e77b1f0309e0699765bc093887734e5e"


def baseline(docs):
    result = {}
    for name, text in docs.items():
        prose = "\n".join(s[4:] for s in text.splitlines())
        found = []
        for c in e.quota.legacy.scan(prose):
            if c.mismatch:
                i = prose.count("\n", 0, c.start) + 1
                p = 4 + c.start - (prose.rfind("\n", 0, c.start) + 1)
                new = format((Decimal(c.nominal_us) / 1000).normalize(), "f")
                found.append([i, p, prose[c.start : c.end], new])
        if found:
            result[name] = found
    return result


def history(base):
    stage = e.sealed()
    need({p.name for p in base.iterdir() if p.is_dir()} == set(stage.jobs))
    records = e.batch.sessions.execute(stage, base, run=False)
    docs = e.originals()
    gold = e.labels(docs)
    texts = e.inputs(docs, gold, stage.jobs)
    projected = {}
    for key, r in records.items():
        name, kind, _ = stage.jobs[key]
        raw = texts[key]
        target = e.apply_edits(docs[name], gold.get(name, []))
        expect = gold.get(name, []) if kind == "original" else []
        item = {k: r[k] for k in ("time", "marks", "issue", "usage")}
        if not r["issue"]:
            for arm in ("A", "B"):
                edits = r["marks"][arm]
                copy = e.apply_edits(raw, edits)
                need((copy == target) == (expect == edits))
                need((copy == raw) == (not edits))
        projected[key] = item
    old = baseline(docs)
    for s, edits in old.items():
        e.apply_edits(docs[s], edits)
    return {"names": sorted(docs), "gold": gold, "legacy": old, "runs": projected}


def assess(expected, edits):
    need(edits == sorted(edits) and len({(i, p) for i, p, _, _ in edits}) == len(edits))
    fixed = sum(row in edits for row in expected)
    return Counter(
        exact=int(edits == expected),
        correct=fixed,
        missed=len(expected) - fixed,
        first=int(bool(expected) and expected[0] in edits),
        repeated=sum(row in edits for row in expected[1:]),
        other=len(edits) - fixed,
        changed=int(bool(edits)),
    )


def summarize(data):
    names, gold, legacy = data["names"], data["gold"], data["legacy"]
    need(
        len(set(names)) == 21
        and len(names) == 21
        and len(gold) == 3
        and set(gold) | set(legacy) <= set(names)
    )
    jobs = e.plan(names, gold)
    need(jobs.keys() == data["runs"].keys())
    old = Counter()
    for name in gold:
        old.update(assess(gold[name], legacy.get(name, [])))
    groups = {}
    usage = Counter()
    for key, (name, kind, rep) in jobs.items():
        expected = gold.get(name, []) if kind == "original" else []
        group = (
            f"wrong{rep}" if expected else ("fixed" if kind == "fixed" else "control")
        )
        counts = groups.setdefault(
            group, {"A": Counter(), "B": Counter(), "sessions": Counter()}
        )
        r = data["runs"][key]
        marks = r["marks"]
        need(bool(r["issue"]) == (marks is None))
        t = counts["sessions"]
        t.update(total=1, failed=int(marks is None))
        usage.update(ms=round(r["time"] * 1000))
        if r["usage"]:
            n, out, cached = r["usage"]
            usage.update(input=n, output=out, cached=cached)
        if marks is None:
            for arm in ("A", "B"):
                counts[arm].update(missed=len(expected))
            continue
        need(marks.keys() == {"accepted", "rejected", "A", "B"})
        t.update(accepted=marks["accepted"], rejected=marks["rejected"])
        for arm in ("A", "B"):
            need(len(marks[arm]) <= marks["accepted"])
            counts[arm].update(assess(expected, marks[arm]))
    return {"old_known_wrong": old, "groups": groups, "usage": usage}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    if args.runs:
        need(history(args.runs) == data)
    print(h.encode(summarize(data)))
