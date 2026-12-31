"""R369. Join the frozen progress labels to outgoing requests and incident keys."""

import json
from collections import defaultdict

from scripts import jitter_score as older
from scripts import pod_absence as pods
from scripts import progress_reads as reading
from scripts import skip_live_result as newer

h, need, study = reading.h, reading.need, reading.study
DOC = study.DOC.with_name("PROGRESS_OUTCOMES.json")
DIGEST = "339790b5e4466ecede203c0352780092fc72b97310f8495a711a5f5cb3ca07e0"


def references():
    """Score against injected mechanisms; preserve V4 grading and the checklist separately."""
    keys = {}
    for source, cases in ((older, older.CASES), (newer, newer.s.CASES)):
        record = h.get(source.DOC)
        need(h.digest(record) == source.DIGEST)
        data = record["data"]
        for k in cases:
            if source is older:
                main = older.trial.p.reference(k)
                truth = [main, *main["also"]]
                route = older.load_inputs()["observations"][k]["simple"]
                route = (
                    [route[0], {"path": "network", "service": "app"}[route[1]]]
                    if route
                    else None
                )
            else:
                truth = study.q.grade._truth(k)
                selection = newer.source.verified()["cases"][k]["decision"]
                route = (
                    [selection["target"], selection["direction"]]
                    if selection["direction"]
                    else None
                )
            expected = {r["object"]["name"]: r["mechanism"] for r in truth}
            need(len(expected) == len(truth) and set(expected) <= set(study.ALIASES))
            need(all(t in reading.DIRECT for t in expected.values()))
            (roots,) = [
                r["roots"] for r in data["labels"] if r["job"] == [k, "original", 1]
            ]
            grades = [
                data["grades"][j]["marks"]
                for j, job in data["jobs"].items()
                if job[:3] == [k, "original", 1]
            ]
            need(len(grades) == 2 and grades[0] == grades[1])
            keys[k] = {
                "expected": expected,
                "afterwards": route,
                "checklist": roots,
                "v4": grades[0],
            }
    return keys


def delivery(root, lock):
    """Exploratory check using the separate transport clock, including failed reads."""
    results = {}
    for audit, declared in (
        (older.audit, older.load_inputs()["observations"]),
        (newer.s.audit, newer.source.verified()["cases"]),
    ):
        folder = root / audit.FOLDER
        for row in audit.receipt(folder):
            k = row["case"]
            seat = folder / "seats" / row["seats"]["A"]
            stream, counts = pods.read(seat)
            need(counts == declared[k]["observed"]["queries"])
            need(h.digest([c for c, _, _ in stream]) == declared[k]["cues"]["receipt"])
            notes = lock["timeline"][k]["notes"]
            actual = (seat / "visible.jsonl").read_text(encoding="utf8").splitlines()
            for i, (n, line) in enumerate(zip(notes, actual, strict=True), 1):
                raw = json.loads(line)
                need(h.digest(raw["note"]) == n["digest"])
                at = raw["time"]
                prior = [
                    (c, r) for c, w, r in stream if w["encoded"] / 1e9 + 0.006 < at
                ]
                after = [
                    (c, w, r) for c, w, r in stream if w["began"] / 1e9 > at + 0.006
                ]
                need([c["n"] for c, r in prior if r is not None] == n["returned"])
                need([c["n"] for c, _, _ in after] == n["after"])
                if not n["strict"]:
                    continue
                need(len(prior) + len(after) == len(stream))
                facts = [pods.facts(c, r) for c, r in prior]
                outcomes = []
                for call, wire, reply in after:
                    cmd = wire["command"]
                    need(cmd[0] == "logs")
                    state = pods.evidence(facts, cmd[1])
                    status = (
                        "ok"
                        if reply is not None
                        else "not_found"
                        if pods.missing(call, cmd[1])
                        else "error"
                    )
                    outcomes.append(
                        [
                            call["n"],
                            status,
                            "A" in pods.alarms(state),
                            state.get("table"),
                        ]
                    )
                results[f"{k}/{i}"] = {
                    "gap_ms": round((after[0][1]["began"] / 1e9 - at) * 1000),
                    "calls": outcomes,
                }
    return results


def compare(point, ref):
    assertions = []
    for name, kind, stance, start, stop in point["agreed"]:
        if name not in ref["expected"]:
            continue
        true = ref["expected"][name]
        bad = (kind == true) == (stance == "exclude")
        final = [m for names, _, m in ref["checklist"] if names == [name]]
        # Only a repeated positive checklist claim proves a repeated written claim.
        # Mere omission cannot establish a continued exclusion.
        repeated = kind in final if stance == "assert" else None
        assertions.append(
            {
                "span": [start, stop],
                "service": name,
                "mechanism": kind,
                "stance": stance,
                "mismatch": bad,
                "same_positive": repeated,
            }
        )
    return assertions


def calculate(proof):
    lock, reads = study.verified(), reading.verified()
    points, cost = reading.paired(lock, reads)
    keys = references()
    cases = {}
    groups = defaultdict(list)
    used = set()
    for k, case in lock["timeline"].items():
        ref = keys[k]
        items = []
        for i, n in enumerate(case["notes"], 1):
            point = points[k, i]
            target = [name for name in ref["expected"] if name in n["mentions"]]
            selected = [name for name in target if n["mentions"][name]]
            record = {
                "id": i,
                "phase": n["phase"],
                "strict": n["strict"],
                "five": n["five"],
                "mention": target,
                "keyword": selected,
                **point,
                "assess": compare(point, ref),
            }
            key = f"{k}/{i}"
            groups[n["digest"]].append(key)
            if n["strict"]:
                entry = proof[key]
                used.add(key)
                gap = entry["gap_ms"]
                need(abs(gap - n["gap_ms"]) <= 10)
                need([row[0] for row in entry["calls"]] == n["after"])
                need(
                    [row[0] for row in entry["calls"] if row[1] == "ok"]
                    == n["after_success"]
                )
                record["timing"] = {
                    m: point[m] * 1000 < gap for m in ("max_seconds", "sum_seconds")
                }
            items.append(record)
        cases[k] = {"source": ref, "notes": items}
    need(used == proof.keys() and keys.keys() == cases.keys())
    summary = {}
    for phase in ("initial", "middle", "strict", "five", "last", "any"):
        rows = [
            (k, p)
            for k, c in cases.items()
            for p in c["notes"]
            if phase in ("any", p["phase"]) or p.get(phase) is True
        ]
        first = {}
        for k, p in rows:
            if any(x["mismatch"] for x in p["assess"]):
                first.setdefault(k, p["id"])
        summary[phase] = {
            "notes": len(rows),
            "first_mismatch": first,
            "sites": sorted({k for k, p in rows}),
            **{
                f: sorted({k for k, p in rows if p[f]})
                for f in (
                    "mention",
                    "keyword",
                    "missing",
                    "disputed",
                    "labels_differ",
                    "agreed",
                    "assess",
                )
            },
        }
    return {
        "input": study.DIGEST,
        "read": reading.DIGEST,
        "wire": proof,
        "cost": cost,
        "duplicates": [v for v in groups.values() if len(v) > 1],
        "cases": cases,
        "summary": summary,
        "advance": len(summary["strict"]["first_mismatch"]) >= 2,
    }


def recover(root):
    need(study.freeze(root) == study.verified())
    need(reading.recover(root) == reading.verified())
    return calculate(delivery(root, study.verified()))


def verified():
    doc = h.get(DOC)
    need(h.digest(doc) == DIGEST and calculate(doc["wire"]) == doc)
    return doc


if __name__ == "__main__":
    result = verified()
    print(result["summary"]["strict"])
    print(result["wire"])
    print(result["cost"], result["advance"])
