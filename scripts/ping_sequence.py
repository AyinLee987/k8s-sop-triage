"""R451. Match the CLI event stream to the archive's independent per-call record."""

import hashlib
import itertools
import json
from collections import Counter
from statistics import median

from scripts import ping_handoff as t
from scripts import route_registration as score

h, need = t.h, t.need
DOC = t.DOC.with_name("PING_SEQUENCE.json")
DIGEST = "bd27d7a4dcee26aa2dbc4e1801f2d0e91d997addb8f5abeb8f2a063477e2b904"


def audit(rec, wire, cfg, arm):
    events = rec["events"]
    need(rec["began"] <= rec["end"])
    times = [rec["began"], *(e[1] for e in events), rec["end"]]
    need(all(x <= y for x, y in itertools.pairwise(times)))
    notes = [e for e in events if e[0] == "note"]
    lookup = [e for e in events if e[0] != "note"]
    steps = [e[0] for e in lookup]
    finals = [e for e in lookup if e[0] == "final"]
    usage = [e for e in lookup if e[0] == "usage"]
    out = finals[0][2] if len(finals) == 1 else None
    tokens = usage[0][2] if len(usage) == 1 else None
    early = bool(len(notes) == 1 and notes[0][2])
    start_gap = wire_gap = page = None
    if not wire:
        clean = steps == ["final", "usage"]
        status = "stop" if clean else "failed"
    else:
        clean = len(wire) == 1 and steps == ["start", "done", "final", "usage"]
        status = "failed"
        if clean:
            start, done = lookup[:2]
            row = wire[0]
            page = done[2]
            text = t.service.reply(cfg, page)
            need(rec["began"] <= row["at"] <= row["ready"] <= done[1])
            need(row["ok"] and row["page"] == page)
            need(
                row["digest"] == hashlib.sha256(text.encode()).hexdigest()
                and h.digest(text) == done[3]
            )
            if early:
                start_gap = start[1] - notes[0][1]
                wire_gap = row["at"] - notes[0][1]
            if arm == "A":
                status = "unrequested"
            elif not notes:
                status = "absent"
            elif len(notes) > 1:
                status = "multiple"
            elif not early:
                status = "invalid"
            elif min(start_gap, wire_gap) <= 0:
                status = "unresolved"
            else:
                status = "ordered"
    clean = bool(
        clean
        and out
        and not rec["code"]
        and tokens
        and all(type(v) is int and v >= 0 for v in tokens)
    )
    return {
        "clean": clean,
        "calls": len(wire),
        "notes": len(notes),
        "timing": status,
        "margins_us": [
            round(v / 1e3, 3) if v is not None else v for v in (start_gap, wire_gap)
        ],
        "prior": notes[0][2] if arm == "C" and early else None,
        "page": page,
        "final": out,
        "tokens": tokens,
        "elapsed": round((rec["end"] - rec["began"]) / 1e9, 3),
        "seal": h.digest([rec, wire]),
    }


def advance(rows):
    return (
        len(rows) == 6
        and all(
            r["clean"] and r["timing"] in ("ordered", "stop", "unrequested")
            for r in rows
        )
        and all(
            any(r["job"][2] == a and r["timing"] == "ordered" for r in rows)
            for a in "BC"
        )
    )


def readback(root, pilot=False):
    lock = t.verified()
    plan = t.prior.verified()
    rows = []
    for i, entry in enumerate(lock["jobs"][: 6 if pilot else 48], 1):
        seat = root / t.FOLDER / f"{i:02}"
        job = entry["job"]
        rec = h.get(seat / "public.json")
        cfg = h.get(seat / "sample.json")
        need(rec["input"] == entry["input"] and t.make(plan, job)[1] == cfg)
        path = seat / "wire.jsonl"
        wire = (
            [json.loads(s) for s in path.read_text(encoding="utf8").splitlines()]
            if path.exists()
            else []
        )
        rows.append({"job": job, **audit(rec, wire, cfg, job[-1])})
    return {"source": t.DIGEST, "advance": advance(rows[:6]), "rows": rows}


def analyze(rec):
    plan = t.prior.verified()
    truth = score.actual()
    need(rec["source"] == t.DIGEST and rec["advance"] == advance(rec["rows"][:6]))
    rows = rec["rows"]
    need(len(rows) == (48 if rec["advance"] else 6))
    need([r["job"] for r in rows] == list(t.tasks(plan))[: len(rows)])
    count = {arm: Counter() for arm in "ABC"}
    for row in rows:
        k, r, arm = row["job"]
        fields = count[arm]
        fields["allocated"] += 1
        fields[row["timing"]] += 1
        fields["notes"] += row["notes"]
        fields["clean"] += row["clean"]
        decision = row["final"] if row["clean"] else None
        route = plan["menus"][k][r][row["page"]] if row["page"] else None
        if route:
            fields[route] += 1
        before = row["prior"] if row["timing"] == "ordered" else None
        marks = {}
        for label, value in [("before", before), ("after", decision)]:
            if value:
                grade = score.grade(value, truth[k])
                fields[label + "_ok"] += grade["first_ok"]
                fields[label + "_error"] += bool(grade["mistakes"])
                marks[label] = grade
        if before and decision:
            fields["changed_priority"] += before["check"] != decision["check"]
            fields["resolved"] += bool(
                marks["before"]["mistakes"] and not marks["after"]["mistakes"]
            )
    for arm, fields in count.items():
        group = [r for r in rows if r["job"][2] == arm]
        fields["seconds"] = round(sum(r["elapsed"] for r in group), 3)
        fields["median_s"] = median(r["elapsed"] for r in group)
        fields["tokens"] = [
            sum(r["tokens"][i] for r in group if r["tokens"]) for i in range(3)
        ]
    return {"counts": count, "pilot": len(rows) == 6}


def collect(root):
    d = readback(root, True)
    if d["advance"]:
        d = readback(root)
    need(not d["advance"])  # R451 ended at the timing gate. No extension results.
    return {**d, **analyze(d)}


def verified():
    t.verified()
    d = h.get(DOC)
    need(h.digest(d) == DIGEST and d["pilot"] and not d["advance"])
    need(d["counts"] == analyze(d)["counts"])
    return d
