"""One frozen read per task, with a conditional second count reader for disagreements."""

from __future__ import annotations

import argparse
import csv
import math
import random
import re
from collections import Counter
from dataclasses import replace
from pathlib import Path

from scripts import handoff_multi_review as review
from scripts import harness_session as h
from scripts import window_count_assessment as labels
from scripts import window_count_extract as x
from scripts import window_count_preview as p
from scripts import window_count_replay as phrasing

SEED = 2026123156
FILE = review.FILE.with_name("HANDOFF_DISAGREEMENT.json")


def require(ok):
    if not ok:
        raise ValueError("inconsistent disagreement review")


def guards():
    page = p.Page(
        1,
        1,
        2,
        "shippingservice",
        "shippingservice-123456789-abcde",
        720,
        1,
        219,
        219,
        28,
        False,
    )
    rows = {
        f"s{i:02}": (it["text"], it["alert"], page, replace(page, removed=0))
        for i, it in enumerate(phrasing.inputs(), 1)
    }
    for key, (text, service, mins, n, truth) in labels.labels().items():
        rows[key] = (text, truth, *labels.paired(service, mins, n))
    require(len(rows) == 60 and sum(r[1] for r in rows.values()) == 26)
    return rows


def schedule(tasks, texts, rng):
    rng.shuffle(tasks)
    jobs = {}
    for slot, (case, mode) in enumerate(tasks, 1):
        ask, schema = review.task(mode)
        h.safe(ask + texts[case])
        jobs[f"{slot:02}"] = ((case, mode), texts[case], ask, schema)
    return jobs


def full_plan(old, texts):
    modes = {case: m for (case, m), *_ in old.values() if m in ("np", "pn")}
    require(len(modes) == 20)
    tasks = [(case, m) for case in sorted(modes) for m in ("p", "n", modes[case][::-1])]
    return schedule(tasks, texts, random.Random(SEED))


def guard_plan(rows, deferred=None):
    rng = random.Random(SEED)
    tasks = []
    for short in (True, False):
        keys = sorted(k for k in rows if k.startswith("s") == short)
        rng.shuffle(keys)
        tasks.extend((k, "np" if i % 2 == 0 else "pn") for i, k in enumerate(keys))
    texts = {k: r[0] for k, r in rows.items()}
    if deferred is not None:
        tasks = [(k, "n") for k in sorted(deferred)]
    return schedule(tasks, texts, rng)


def guard_read(text, context, equal, claims, *, rule=False):
    return {
        "n": review.bind(claims, ([context], set()), text, rule=rule),
        "equal": review.bind(claims, ([equal], set()), text, rule=rule),
    }


def pages(rows):
    return {r[0] for r in rows}


def joint(entry):
    (mode,) = (m for m in entry["sessions"] if m in ("np", "pn"))
    return entry["sessions"][mode]


def dispute(entry):
    j = joint(entry)
    return j["valid"] and pages(j["n"]) != pages(entry["rule"])


def collect(base, *, execute=False, resume=False):
    old, texts, contexts, items, refs = review.material()
    review.check_targets(texts, refs, old)
    rows = guards()
    full = full_plan(old, texts)
    short = guard_plan(rows)
    if resume:
        require(execute and base.is_dir())
    elif execute:
        base.mkdir(parents=True)

    def run(name, jobs):
        path = base / name
        if not jobs:
            require(not path.exists())
            return
        results = x.fixed_jobs(
            path, jobs, execute=execute, resume=resume and path.is_dir()
        )
        require(len(results) == len(jobs))
        for (case, mode), (slot, text, proof, answer, usage) in results.items():
            require(jobs[slot][:2] == ((case, mode), text))
            rec = {"slot": slot, "event": proof, "usage": usage}
            if name == "full":
                rec.update(
                    review.evaluate(
                        case, mode, text, contexts[case], items, refs, answer
                    )
                )
            else:
                _, _, pg, eq = rows[case]
                rec.update(
                    review.evaluate(case, mode, text, ([pg], set()), {}, {}, answer)
                )
                if "n" in rec:
                    _, claims = x.extract(text, {"claims": answer["claims"]})
                    rec["equal"] = review.bind(claims, ([eq], set()), text)
            yield case, mode, rec

    ledger = {}
    for case in sorted({k for (k, _), *_ in full.values()}):
        text = texts[case]
        ledger[case] = {
            "targets": review.targets(case, refs),
            "rule": review.bind(p.claims(text), contexts[case], text, rule=True),
            "sessions": {},
        }
    for case, (text, truth, pg, eq) in rows.items():
        checks = guard_read(text, pg, eq, list(p.claims(text)), rule=True)
        ledger[case] = {
            "truth": truth,
            "rule": checks["n"],
            "equal": checks["equal"],
            "sessions": {},
        }
    for name, jobs in (("full", full), ("guards", short)):
        for case, mode, rec in run(name, jobs):
            ledger[case]["sessions"][mode] = rec
    deferred = {k for k in rows if dispute(ledger[k])}
    for case, mode, rec in run("deferred", guard_plan(rows, deferred)):
        ledger[case]["sessions"][mode] = rec
    return ledger


def resolve(entry, arm):
    """Return pages, pair grades and the reads this policy needed."""
    runs = entry["sessions"]
    j = joint(entry)
    if arm == "D":
        n, pair = runs["n"], runs["p"]
        return pages(n.get("n", [])), pair.get("p", []), [n, pair]
    require(arm in ("A", "B", "C"))
    a = pages(j.get("n", []))
    b = pages(entry["rule"])
    result = a
    reads = [j]
    if arm == "B":
        result = a | b
    elif arm == "C" and dispute(entry):
        split = runs["n"]
        reads.append(split)
        confirmed = pages(split["n"]) if split["valid"] else set()
        result = (a & b) | ((a ^ b) & confirmed)
    return result, j.get("p", []), reads


def score(entry, arm):
    hits, pairs, reads = resolve(entry, arm)
    valid = all(r["valid"] for r in reads)
    stats = Counter(
        records=1,
        calls=len(reads),
        incomplete=sum(not r["valid"] for r in reads),
        valid=int(valid),
        alerts=len(hits) + len(pairs),
    )
    for r in reads:
        stats.update(r["usage"])
    for r in pairs:
        stats["pair_" + r[-1]] += 1
    if "truth" in entry:
        stats["equal"] += len(entry["equal"]) + sum(
            len(r.get("equal", [])) for r in reads
        )
        stats["positive" if entry["truth"] else "negative"] += 1
        if valid:
            stats[
                ("tp" if hits else "fn") if entry["truth"] else ("fp" if hits else "tn")
            ] += 1
        else:
            stats["missing_positive" if entry["truth"] else "missing_negative"] += 1
        return stats
    target = entry["targets"]
    n = set(target["n"])
    p_ref = {tuple(k) for k in target["p"]}
    strict = {tuple(r[:2]) for r in pairs if r[-1] == "both"}
    require(strict <= p_ref)
    covered = valid and n <= hits and strict == p_ref
    stats.update(
        n_reference=len(n),
        p_reference=len(p_ref),
        n_found=len(n & hits),
        p_found=len(strict),
        new_n=len(hits - n),
        mixed=int(bool(n and p_ref)),
        mixed_covered=int(bool(n and p_ref and covered)),
        positive=int(bool(n or p_ref)),
        positive_covered=int(bool((n or p_ref) and covered)),
    )
    return stats


def check_read(s, mode, slot):
    require(s["slot"] == slot and re.fullmatch(r"[a-f0-9]{64}", s["event"]))
    require(type(s["valid"]) is bool)
    if s["usage"]:
        u = s["usage"]
        require(
            set(u) == {"tokens", "cached", "output", "seconds"}
            and all(
                type(u[k]) is int and u[k] >= 0 for k in ("tokens", "cached", "output")
            )
            and max(u["cached"], u["output"]) <= u["tokens"]
            and math.isfinite(u["seconds"])
            and u["seconds"] >= 0
        )
    if s["valid"]:
        require(s["usage"] and all((k in s) == (k in mode) for k in review.NAMES))
        require(not s.get("invalid_p") and not s.get("extracted", {}).get("invalid"))
    for k in review.NAMES:
        if k in s:
            require(k in mode)


def validate(ledger):
    """Replay public checks. Proving the literal spans still needs the original files."""
    old = h.get(review.FILE)
    review.summarize(old)
    refs = review.judge.reference()
    with (FILE.parent / "WINDOW_COUNT_CLAIMS.csv").open(
        encoding="utf8", newline=""
    ) as f:
        index = {(r["case"], int(r["call"])): r for r in csv.DictReader(f)}
    texts = dict.fromkeys(old, "")
    prior = review.plan(texts, [k for k, e in old.items() if "p" in e["sessions"]])
    full = full_plan(prior, texts)
    rows = guards()
    require(set(ledger) == {k for (k, _), *_ in full.values()} | set(rows))
    extra = {k for k in rows if dispute(ledger[k])}
    scheduled = {}
    for block in (full, guard_plan(rows), guard_plan(rows, extra)):
        for slot, ((k, mode), *_) in block.items():
            scheduled.setdefault(k, {})[mode] = slot
    for k, e in ledger.items():
        runs = e["sessions"]
        require(set(runs) == set(scheduled[k]))
        for mode, s in runs.items():
            check_read(s, mode, scheduled[k][mode])
            review.check_pairs(k, s.get("p", []), refs)
        if k in rows:
            text, truth, pg, eq = rows[k]
            rule = guard_read(text, pg, eq, list(p.claims(text)), rule=True)
            require(
                e["truth"] is truth
                and e["rule"] == rule["n"]
                and e["equal"] == rule["equal"]
            )
            for s in runs.values():
                if "n" not in s:
                    continue
                require(s["equal"] == [] and len(s["n"]) <= 1)
                for call, sent, visible, line, a, b in s["n"]:
                    require(
                        (call, sent, visible) == (1, 1, 2)
                        and 0 <= a < b <= len(text)
                        and text.count("\n", 0, a) + 1 == line
                        and b <= a + 600
                    )
        else:
            require(
                "truth" not in e
                and e["targets"] == old[k]["targets"]
                and e["rule"] == old[k]["rule"]
            )
            for s in runs.values():
                review.check_pages(
                    k, s.get("n", []), index, old[k]["steps"]["terminal"]
                )


def summarize(ledger):
    validate(ledger)
    result = {}
    for case, entry in ledger.items():
        kind = (
            "full"
            if "truth" not in entry
            else ("wording" if case.startswith("s") else "independent")
        )
        group = result.setdefault(kind, {})
        for arm in "ABCD" if kind == "full" else "ABC":
            group.setdefault(arm, Counter()).update(score(entry, arm))
    for group in result.values():
        for counter in group.values():
            counter["seconds"] = round(counter["seconds"], 2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if args.folder is None:
        if args.execute or args.resume:
            parser.error("private run directory required")
        data = h.get(FILE)
    else:
        data = collect(args.folder, execute=args.execute, resume=args.resume)
    print(h.encode(summarize(data)))


if __name__ == "__main__":
    main()
