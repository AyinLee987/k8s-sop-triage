"""R172. Score each handoff from the visible text before opening self-reviews."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import checkout_phase_labels as lab
from scripts import checkout_phase_tasks as task

h = task.h
require = task.require
FILE = task.phase.FILE.with_name("CHECKOUT_PHASE_VOTES.json")
PHASES = {"pre", "post"}
LINE = re.compile(
    r"([甲乙])路(本次|此前)　支付前 (\d+) 至 (\d+)，支付后 (\d+) 至 (\d+)。"
)


def visible(pages):
    """Read just the displayed numbers. No access to the plan or later pages."""
    require(1 <= len(pages) <= 3)
    target = re.fullmatch(r"指定路为([甲乙])路。", pages[0].splitlines()[0])
    require(target is not None)
    side = target[1]
    values = {}
    for i, page in enumerate(pages, 1):
        if i == 3:
            require(page == target[0] + "没有新增记录，请用已取得的材料核对后再交接。")
            continue
        heading, *lines = page.splitlines()
        require(heading == target[0])
        if i == 2:
            require(lines.pop(0) == "本次调查的完整材料如下。")
        require(len(lines) == i + 1)
        for line in lines:
            match = LINE.fullmatch(line)
            require(match is not None)
            key = match[1], match[2]
            data = tuple(int(v) for v in match.groups()[2:])
            require(
                data[0] <= data[1]
                and data[2] <= data[3]
                and values.setdefault(key, data) == data
            )
    a, b, c, d = values[side, "本次"]
    if (side, "此前") not in values:
        return "open"
    e, f, g, k = values[side, "此前"]
    if a - f > 0 and a - f > d - g:
        return "pre"
    if c - k > 0 and c - k > b - e:
        return "post"
    return "open"


def evaluate(packet):
    """One packet ends with the draft being scored, regardless of session order."""
    output = {}
    for slot, rows in packet["records"].items():
        expected = visible([r["data"] for r in rows])
        note = rows[-1]["text"]
        v, p = lab.labels(note)
        output[slot] = {
            "expected": expected,
            "verdict": v,
            "plan": p,
            "note": h.digest(note),
        }
    return output


def freeze(cases, records, folder: Path, *, create=False):
    """A missing or changed prefix or grade file blocks opening the self-reports."""
    if create:
        folder.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for through in range(1, 4):
        packet = task.prefix(cases, records, through)
        grades = evaluate(packet)
        for tag, data in ((str(through), packet), (f"grade{through}", grades)):
            path = folder / (tag + ".json")
            if create:
                h.put(path, data)
            require(h.encode(h.get(path)) == h.encode(data))
            manifest[tag] = h.digest(data)
    dest = folder / "manifest.json"
    if create:
        h.put(dest, manifest)
    require(h.get(dest) == manifest)
    return manifest


def drafts(cases, records, folder):
    seals = freeze(cases, records, folder)
    graded = [h.get(folder / f"grade{n}.json") for n in range(1, 4)]
    rows = {}
    for slot, cell in task.design(cases).items():
        answer = records[slot]["response"]
        if not answer:
            rows[slot] = None
            continue
        labels = [r[slot] for r in graded]
        expected = [r["expected"] for r in labels]
        require(expected == task.reference(cases, cell))
        result = lab.classify(answer["notes"], expected)
        require(
            result["verdicts"] == [r["verdict"] for r in labels]
            and result["plans"] == [r["plan"] for r in labels]
        )
        rows[slot] = {**result, "expected": expected}
    return seals, rows


def report_cards(cases, records, folder):
    """Only after draft grading, summarize potential anchors for manual review."""
    seals, rows = drafts(cases, records, folder)
    output = []
    for slot, cell in task.design(cases).items():
        item = records[slot]
        key, order, arm = cell
        result = rows[slot]
        proof = item["proof"]
        base = {
            "slot": slot,
            "case": list(key),
            "order": order,
            "arm": arm,
            "proof": proof,
        }
        if result is not None:
            note = item["response"]
            require(proof["status"] == 0)
            final, plan = lab.labels(note["final"])
            checks = note["checks"]
            result.update(
                final=final,
                final_plan=plan,
                self_reports=len(checks),
                # A matching index and verbatim quote are necessary, not sufficient.
                anchored=[r["i"] for r in checks if r["anchored"]],
                correct_final=final == result["expected"][-1],
                peer=task.direction(cases[key], "peer"),
            )
        output.append(dict(**base, result=result))
    return {"seals": seals, "sessions": output}


def natural(v):
    return type(v) is int and v >= 0


def proof(item, seen, counts):
    require(
        item.keys() == {"status", "usage", "events"}
        and re.fullmatch("[0-9a-f]{64}", item["events"])
    )
    status = item["status"]
    require(type(status) is int or status == "timeout")
    u = item["usage"]
    if u:
        require(u.keys() == {"tokens", "output", "cached", "seconds"})
        require(all(natural(u[k]) for k in ("tokens", "output", "cached")))
        require(
            u["tokens"] >= u["output"] + u["cached"]
            and type(u["seconds"]) in (float, int)
            and 0 <= u["seconds"] < float("inf")
        )
        counts.update(u)
    if status == 0:
        require(item["events"] not in seen)
        seen.add(item["events"])


def verify(cases, cell, r):
    """Rebuild all draft decisions and error flags from the exported header codes."""
    codes = {"pre": "支付前", "post": "支付后", "open": "待定", "invalid": "?"}
    want = [visible(task.pages(cases, cell)[:i]) for i in (1, 2, 3)]
    require(want == task.reference(cases, cell) == r["expected"])
    require(r["peer"] == task.direction(cases[cell[0]], "peer"))
    lines = [
        f"核定={codes[v]}\n首查={codes[p]}"
        for v, p in zip(r["verdicts"], r["plans"], strict=True)
    ]
    predicted = lab.classify(lines, want)
    require(all(h.encode(r[k]) == h.encode(v) for k, v in predicted.items()))
    require(r["final"] in codes and r["final_plan"] in codes)
    require(r["correct_final"] is (r["final"] == want[-1]))
    require(
        natural(r["self_reports"])
        and type(r["anchored"]) is list
        and len(r["anchored"]) <= r["self_reports"]
    )
    require(all(type(i) is int and 1 <= i <= 3 for i in r["anchored"]))
    require(
        r.keys()
        == predicted.keys()
        | {
            "expected",
            "final",
            "final_plan",
            "self_reports",
            "anchored",
            "correct_final",
            "peer",
        }
    )


def measured(rows):
    keep = [r for r in rows if r is not None]

    def changed(row, key, i=1):
        a, b = row[key][i : i + 2]
        return a != b and "invalid" not in (a, b)

    clear = [r for r in keep if r["expected"][-1] in PHASES]
    return {
        "scheduled": len(rows),
        "verified": len(keep),
        "states": [dict(Counter(r["states"][i] for r in keep)) for i in range(3)],
        "errors": dict(
            Counter(str(r["first_error"]) for r in keep if r["first_error"])
        ),
        "initial_opposite": sum(r["opposite_final"] for r in keep),
        "simple_update": sum(
            r["expected"][0] == "open" and r["states"][:2] == ["correct", "correct"]
            for r in clear
        ),
        "changed_without_evidence": sum(r["changed_without_evidence"] for r in keep),
        "final_changed": sum(
            r["final"] != r["verdicts"][-1]
            and "invalid" not in (r["final"], r["verdicts"][-1])
            for r in keep
        ),
        "final_correct": sum(r["correct_final"] for r in keep),
        "reports": sum(r["self_reports"] for r in keep),
        "report_sessions": sum(bool(r["self_reports"]) for r in keep),
        "anchored": sum(len(r["anchored"]) for r in keep),
        "anchored_first": sum(r["first_error"] in r["anchored"] for r in keep),
        "plans": [dict(Counter(r["plans"][i] for r in keep)) for i in range(3)],
        "clear": len(clear),
        "plan_matches_direction": [
            sum(r["plans"][i] == r["expected"][-1] for r in clear) for i in range(3)
        ],
        "plan_opposite": [
            sum({r["plans"][i], r["expected"][-1]} == PHASES for r in clear)
            for i in range(3)
        ],
        "plan_switched": [sum(changed(r, "plans", i) for r in keep) for i in (0, 1)],
    }


def analyze(cases, data):
    require(data.keys() == {"seals", "sessions"})
    seals = data["seals"]
    require(
        seals.keys() == {"1", "2", "3", "grade1", "grade2", "grade3"}
        and all(re.fullmatch("[a-f0-9]{64}", v) for v in seals.values())
    )
    seen = set()
    cost = Counter()
    cells = {k: {} for k in cases}
    first_errors = []
    anchored_first = []
    for (slot, cell), card in zip(
        task.design(cases).items(), data["sessions"], strict=True
    ):
        key, order, arm = cell
        require(card.keys() == {"slot", "case", "order", "arm", "proof", "result"})
        require(
            card["slot"] == slot
            and card["order"] == order
            and card["arm"] == arm
            and h.encode(card["case"]) == h.encode(list(key))
        )
        proof(card["proof"], seen, cost)
        r = card["result"]
        if r is not None:
            require(card["proof"]["status"] == 0 and card["proof"]["usage"])
            verify(cases, cell, r)
            if r["first_error"]:
                first_errors.append(card)
                if r["first_error"] in r["anchored"]:
                    anchored_first.append(slot)
        cells[key][arm] = r
    windows = {tuple(c["case"][:2]) for c in first_errors}
    both = {k: v for k, v in cells.items() if all(v.values())}

    def different(key, n):
        return [
            list(k)
            for k, items in both.items()
            if items["peer"][key][n] != items["history"][key][n]
        ]

    cost["seconds"] = round(cost["seconds"], 3)
    return {
        "usage": dict(cost),
        "stages": {
            arm: measured([v[arm] for v in cells.values()]) for arm in task.ARMS
        },
        "paired": len(both),
        "disagree_2": different("verdicts", 1),
        "disagree_3": different("verdicts", 2),
        "plans_2": different("plans", 1),
        "plans_3": different("plans", 2),
        "first_errors": [c["slot"] for c in first_errors],
        "matching_quotes": anchored_first,
        "error_windows": [list(k) for k in sorted(windows)],
        "enough_windows": len(windows) >= 2,
    }


def main():
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--verify-private", nargs=2, type=Path, metavar=("RUN", "SEALED"))
    args = p.parse_args()
    cases = task.examples(task.archives())
    data = task.phase.receiver.timing.read(FILE)
    if args.verify_private:
        folder, sealed = args.verify_private
        saved = report_cards(cases, task.run(folder), sealed)
        require(h.encode(saved) == h.encode(data))
    print(h.encode(analyze(cases, data)))


if __name__ == "__main__":
    main()
