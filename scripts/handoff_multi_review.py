"""Compare simultaneous and separate reviews on the same private FL manuscripts.

Reviews are independent of the tool-action locator. A cited page was visible at
a particular turn. It does not date the first misinterpretation by the author.
"""

from __future__ import annotations

import argparse
import csv
import random
from collections import Counter
from pathlib import Path

from scripts import contrary_claims as pairs
from scripts import contrary_review as judge
from scripts import harness_session as h
from scripts import window_count_claims as counts
from scripts import window_count_extract as numbers
from scripts import window_count_preview as pages

SEED = 2026123152
NAMES = {"n": "claims", "p": "pairs"}
FILE = Path(__file__).resolve().parents[1] / "docs" / "HANDOFF_MULTI_REVIEW.json"


def require(ok):
    if not ok:
        raise ValueError("inconsistent multi-issue review")


def task(mode):
    if mode == "n":
        return numbers.ASK, numbers.FORM
    if mode == "p":
        return judge.REQUEST, judge.SHAPE
    require(mode in ("np", "pn"))
    specs = {"n": numbers.FORM, "p": judge.SHAPE}
    instructions = {
        "n": numbers.ASK.removesuffix("以下是要阅读的整份材料\n"),
        "p": judge.REQUEST.removesuffix("以下是完整原稿。\n"),
    }
    fields = {NAMES[k]: specs[k]["properties"][NAMES[k]] for k in mode}
    steps = [f"{NAMES[k]}\n{instructions[k]}" for k in mode]
    return (
        "请对同一份终稿完成两个独立任务。各项要求只适用于相应数组，均允许空数组。\n"
        + "\n".join(steps)
        + "\n以下是完整原稿。\n",
        h.schema(**fields),
    )


def plan(texts, parsed):
    require(set(parsed) <= set(texts))
    rng = random.Random(SEED)
    cases = sorted(parsed)
    rng.shuffle(cases)
    runs = [(case, "n") for case in sorted(texts)]
    for i, case in enumerate(cases):
        runs.extend([(case, "p"), (case, "np" if i % 2 == 0 else "pn")])
    rng.shuffle(runs)
    return {
        f"{i:02}": ((case, mode), texts[case], *task(mode))
        for i, (case, mode) in enumerate(runs, 1)
    }


def material():
    records = sorted(pages.source.ordered())
    counts.verify(records, [q for row in records for q in counts.receipts(*row)])
    finals, items = pairs.corpus()
    refs = judge.reference()
    require(
        set(refs)
        == {
            (case, root, i)
            for (case, root), field in items.items()
            for i in range(len(field["alternatives"]))
        }
    )
    texts, contexts = {}, {}
    for case, history, _ in records:
        require(
            history[-1]["role"] == "assistant" and not history[-1].get("tool_calls")
        )
        text = history[-1]["content"]
        require(case not in texts and finals.get(case, text) == text)
        h.safe(text)
        texts[case] = text
        contexts[case] = pages.pages(history[:-1])
    planned = plan(texts, finals)
    require(len(texts) == len(set(texts.values())) == 24 and len(planned) == 64)
    require(
        Counter(mode for (_, mode), *_ in planned.values())
        == {"n": 24, "p": 20, "np": 10, "pn": 10}
    )
    return planned, texts, contexts, items, refs


def targets(case, refs):
    rows = [
        call
        for k, _, _, _, _, _, kind, call in counts.READINGS
        if k == case and kind == "total"
    ]
    conflicts = [
        [i, j] for (k, i, j), ref in refs.items() if k == case and ref[0] in ("A", "B")
    ]
    return {"n": sorted(rows), "p": sorted(conflicts)}


def check_targets(texts, refs, jobs):
    both = {k for (k, m), *_ in jobs.values() if m == "p"}
    totals = Counter()
    for case in texts:
        t = targets(case, refs)
        totals["primary" if case in both else "other"] += len(t["n"])
        totals["pairs"] += len(t["p"])
        totals["mixed"] += bool(t["p"] and t["n"])
    require(totals == {"primary": 4, "other": 1, "pairs": 3, "mixed": 2})
    return totals


def bind(claims, context, text, *, rule=False):
    result = {}
    for c in claims:
        pg = pages.bind(c, *context)
        if pg is None:
            continue
        # The rule gives offsets within a line. The model verifier returns
        # absolute character offsets. Publish both as offsets into the raw text.
        prefix = (
            sum(map(len, text.splitlines(keepends=True)[: c.line - 1])) if rule else 0
        )
        left, right = prefix + c.left, prefix + c.right
        require(
            0 <= left < right <= len(text) and text.count("\n", 0, left) + 1 == c.line
        )
        result.setdefault(
            pg.index, [pg.index, pg.sent, pg.visible, c.line, left, right]
        )
    return [result[k] for k in sorted(result)]


def evaluate(case, mode, text, context, items, refs, answer):
    out = {"valid": False}
    if type(answer) is not dict or set(answer) != {NAMES[k] for k in mode}:
        return out
    if "n" in mode:
        stats, claims = numbers.extract(text, {"claims": answer["claims"]})
        out["extracted"] = dict(stats)
        out["n"] = bind(claims, context, text)
    if "p" in mode:
        data = answer["pairs"]
        if (
            type(data) is not list
            or len(data) > 3
            or not all(type(x) is dict for x in data)
        ):
            out["invalid_p"] = True
        else:
            out["p"] = [
                list(row[1:])
                for row in judge.classify(case, items, refs, {"pairs": data})
                if row[0]
            ]
    out["valid"] = not out.get("invalid_p") and not out.get("extracted", {}).get(
        "invalid"
    )
    return out


def collect(folder, *, execute=False, resume=False):
    from scripts import checkout_review_steps

    jobs, texts, contexts, items, refs = material()
    check_targets(texts, refs, jobs)
    steps = checkout_review_steps.positions()
    require(set(steps) == set(texts))
    ledger = {}
    for case, text in texts.items():
        context = contexts[case]
        ledger[case] = {
            "steps": steps[case],
            "targets": targets(case, refs),
            "rule": bind(pages.claims(text), context, text, rule=True),
            "sessions": {},
        }
    raw = numbers.fixed_jobs(folder, jobs, execute=execute, resume=resume)
    require(len(jobs) == len(raw))
    for (case, mode), (slot, text, digest, answer, usage) in raw.items():
        require(jobs[slot][:2] == ((case, mode), text))
        verdict = evaluate(case, mode, text, contexts[case], items, refs, answer)
        ledger[case]["sessions"][mode] = {
            "slot": slot,
            "event": digest,
            "usage": usage,
            **verdict,
        }
    return ledger


def select(entry, arm):
    runs = entry["sessions"]
    if arm == "only":
        require(set(runs) == {"n"})
        return runs["n"], {}, [runs["n"]]
    (mode,) = (k for k in runs if k in ("np", "pn"))
    require(set(runs) == {"p", "n", mode})
    if arm == "A":
        return {"n": entry["rule"]}, runs["p"], [runs["p"]]
    if arm == "B":
        return runs[mode], runs[mode], [runs[mode]]
    require(arm == "C")
    return runs["n"], runs["p"], [runs["n"], runs["p"]]


def score(entry, arm):
    n, p, group = select(entry, arm)
    expected = entry["targets"]
    demanded = set(expected["n"])
    paired = {tuple(r) for r in expected["p"]}
    found = {r[0] for r in n.get("n", ())}
    pairs_out = p.get("p", [])
    strict = {tuple(r[:2]) for r in pairs_out if r[-1] == "both"}
    require(strict <= paired)
    valid = all(g["valid"] for g in group)
    covered = valid and demanded <= found and strict == paired
    mixed = bool(demanded and paired)
    stats = Counter(
        records=1,
        valid=int(valid),
        calls=len(group),
        incomplete=sum(not g["valid"] for g in group),
        n_reference=len(demanded),
        p_reference=len(paired),
        n_found=len(demanded & found),
        p_found=len(strict),
        new_n=len(found - demanded),
        total_alerts=len(found) + len(pairs_out),
        mixed=int(mixed),
        mixed_covered=int(mixed and covered),
        positive=int(bool(demanded or paired)),
        positive_covered=int(bool(demanded or paired) and covered),
    )
    for r in pairs_out:
        stats["pair_" + r[-1]] += 1
    for g in group:
        stats.update(g["usage"])
    return stats


def check_pairs(case, lines, refs):
    seen = set()
    for row in lines:
        i, j, label, field, a, b, x, y, published = row
        require(all(type(k) is int for k in (i, j, a, b, x, y)))
        if published == "invalid":
            require([label, field, a, b, x, y] == ["", "", -1, -1, -1, -1])
            continue
        ref = refs[case, i, j]
        if (i, j) in seen:
            require(published == "repeat")
            continue
        seen.add((i, j))
        require(
            label in ("A", "B")
            and all(
                (l == r == -1) or (0 <= l < r <= l + 180) for l, r in ((a, b), (x, y))
            )
        )
        if ref[0] == "N":
            grade = "extra"
        elif ref[0] == "U":
            grade = "unsettled"
        elif (label, field) != ref[:2]:
            grade = "different"
        else:
            matched = (a <= ref[2] < ref[3] <= b) + (x <= ref[4] < ref[5] <= y)
            grade = ("off", "partial", "both")[matched]
        require(grade == published)


def check_pages(case, rows, index, terminal):
    seen = set()
    for row in rows:
        require(all(type(v) is int for v in row))
        call, sent, visible, line, a, b = row
        page = index[case, call]
        require(
            call not in seen
            and 0 < sent < visible <= terminal
            and line > 0
            and 0 <= a < b <= a + 600
            and (int(page["sent"]), int(page["visible"])) == (sent, visible)
            and page["multiple"] == "0"
            and 0 <= int(page["max_in_window"]) < int(page["total"])
        )
        seen.add(call)


def validate(ledger):
    """Recheck published positions. Original text matching requires the private receipts."""
    with (FILE.parent / "WINDOW_COUNT_CLAIMS.csv").open(
        encoding="utf8", newline=""
    ) as f:
        index = {(r["case"], int(r["call"])): r for r in csv.DictReader(f)}
    with (FILE.parent / "CONTRARY_CLAIMS.csv").open(encoding="utf8", newline="") as f:
        parsed = {r["run"] for r in csv.DictReader(f)}
    require(len(index) == 532 and len(parsed) == 20)
    refs = judge.reference()
    require({case for case, _ in index} == set(ledger))
    jobs = plan(dict.fromkeys(ledger, ""), parsed)
    require(len(jobs) == 64)
    for case, entry in ledger.items():
        require(entry["targets"] == targets(case, refs))
        terminal = entry["steps"]["terminal"]
        check_pages(case, entry["rule"], index, terminal)
        for mode, s in entry["sessions"].items():
            require(jobs[s["slot"]][0] == (case, mode))
            require(type(s["valid"]) is bool and len(s["event"]) == 64)
            if s["valid"]:
                require(set(s["usage"]) == {"tokens", "cached", "output", "seconds"})
                require(all((k in s) == (k in mode) for k in NAMES))
            check_pages(case, s.get("n", []), index, terminal)
            check_pairs(case, s.get("p", []), refs)


def summarize(ledger):
    validate(ledger)
    totals = {k: Counter() for k in ("A", "B", "C", "only")}
    slots = set()
    for entry in ledger.values():
        modes = entry["sessions"]
        for rec in modes.values():
            require(rec["slot"] not in slots)
            slots.add(rec["slot"])
        arms = ("only",) if set(modes) == {"n"} else ("A", "B", "C")
        for arm in arms:
            totals[arm].update(score(entry, arm))
    require(slots == {f"{i:02}" for i in range(1, 65)})
    for name, s in totals.items():
        require(
            (s["records"], s["n_reference"], s["p_reference"], s["mixed"])
            == ((4, 1, 0, 0) if name == "only" else (20, 4, 3, 2))
        )
        if "seconds" in s:
            s["seconds"] = round(s["seconds"], 2)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--export", type=Path)
    args = parser.parse_args()
    if args.folder is None:
        if args.execute or args.export or args.resume:
            parser.error("private run directory required")
        data = h.get(FILE)
    else:
        data = collect(args.folder, execute=args.execute, resume=args.resume)
    summary = summarize(data)
    if args.export:
        with args.export.open("x", encoding="utf-8", newline="\n") as f:
            lines = [h.encode(k) + ":" + h.encode(v) for k, v in data.items()]
            f.write("{\n" + ",\n".join(lines) + "\n}\n")
    print(h.encode(summary))


if __name__ == "__main__":
    main()
