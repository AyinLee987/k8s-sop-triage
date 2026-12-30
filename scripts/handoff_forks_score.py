"""R286. Score executed continuations and their controlled single-decision contrasts."""

from __future__ import annotations

from collections import Counter

from scripts import grade_coverage as cover
from scripts import handoff_forks as q
from scripts import impact_split_score as usage
from scripts import symptom_joint_score as joint
from scripts import symptom_self_score as previous

h, need = q.h, q.need
DOC = cover.DOC.with_name("HANDOFF_FORKS.json")
DIGEST = "a740412ad7ae97fcec0c2d0282de9452895f5e0c23efd072d095b4e032da6c54"
MEASURES = ("single", "v4", "strict")


def book():
    records = cover.check()["records"]
    joint.check()
    ids, grades = joint.read(h.get(joint.DOC))
    table = {}
    for row in records:
        name, v = row["name"], tuple(row["move"])
        a, b = [grades[name, v, r] for r in (1, 2)]
        need(
            a is not None
            and b is not None
            and row["v4"] == (a["success"] and b["success"])
        )
        table[name, v] = {
            "single": cover.qualifies(row, "single"),
            "v4": row["v4"],
            "strict": a["strict"] and b["strict"],
        }
    need(len(table) == 137)
    return ids, table


def paired(values):
    need(len(values) == 2)
    if None in values:
        return "missing"
    need(all(type(v) is bool for v in values))
    if values[0] != values[1]:
        return "split"
    return "yes" if values[0] else "no"


def difference(x, y):
    if "missing" in (x, y):
        return "missing"
    if "split" in (x, y):
        return "unstable"
    return {
        ("yes", "no"): "harm",
        ("no", "yes"): "rescue",
        ("yes", "yes"): "both",
        ("no", "no"): "neither",
    }[x, y]


def propagation(i, left, right):
    """Both sides have exactly the same inputs except the indicated bit."""
    keep, remove = (left, right) if i not in left["start"] else (right, left)
    need(set(remove["start"]) == set(keep["start"]) | {i} and i not in keep["start"])

    def answer(arm):
        return paired([None if x is None else i in x for x in arm["end"]])

    a, b = answer(keep), answer(remove)
    return {
        "missing": "missing",
        "unstable": "unstable",
        "rescue": "follow",
        "harm": "reverse",
        "both": "always_move",
        "neither": "always_keep",
    }[difference(a, b)]


def spillover(i, left, right):
    if any(x is None for x in left["end"] + right["end"]):
        return "missing"
    a, b = [[sorted(set(x) - {i}) for x in arm["end"]] for arm in [left, right]]
    if a[0] != a[1] or b[0] != b[1]:
        return "unstable"
    return "changed" if a[0] != b[0] else "same"


def paths(rows, slots):
    jobs = q.design(slots)
    need(rows.keys() == jobs.keys())
    results = {}
    for j, (s, arm, r) in jobs.items():
        obj = rows[j]
        need(bool(obj["issue"]) == (obj["marks"] is None))
        v = q.ARMS[arm]
        after = previous.decision(
            slots[s], list(v or ()), "I" if v is None else "S", obj["marks"]
        )
        results[s, v, r] = after
    need(len(results) == len(jobs) == 238)
    return results


def trail(s, start, end, table):
    need(len(end) == 2)
    return {
        "start": start,
        "end": end,
        "grade": {
            metric: paired(
                [
                    None if item is None else table[s, tuple(item)][metric]
                    for item in end
                ]
            )
            for metric in MEASURES
        },
    }


def flagged(s, ix, labels, end):
    if None in end:
        return {"true_removed": None, "unknown_removed": None, "extra_kept": None}
    seen = set(end[0]) | set(end[1])
    return {
        "true_removed": sorted(i for i in seen if labels.get((s, i)) is False),
        "unknown_removed": sorted(i for i in seen if (s, i) not in labels),
        "extra_kept": sorted(
            i for i in ix if labels.get((s, i)) is True and not all(i in x for x in end)
        ),
    }


def case(s, ix, initial, labels, outs, table):
    def compare(v):
        return trail(
            s, None if v is None else list(v), [outs[s, v, r] for r in (1, 2)], table
        )

    def direct(v):
        return trail(s, v, [v, v], table)

    def effects(after):
        return {m: difference(main["grade"][m], after["grade"][m]) for m in MEASURES}

    main = compare(tuple(initial))
    blind = compare(None)
    variants = {}
    for i in ix:
        alt = compare(tuple(sorted(set(initial) ^ {i})))
        label = labels.get((s, i))
        initial_ok = None if label is None else label == (i in initial)
        acc = {}
        for k, row in (("base", main), ("flipped", alt), ("blind", blind)):
            acc[k] = (
                "unlabelled"
                if label is None
                else paired(
                    [None if x is None else ((i in x) == label) for x in row["end"]]
                )
            )
        variants[str(i)] = {
            "initial_ok": initial_ok,
            "action": propagation(i, main, alt),
            "other": spillover(i, main, alt),
            "correct": acc,
            "flip": alt,
            "effect": effects(alt),
        }
    joint_row = None
    if len(ix) == 2:
        both = compare(tuple(sorted(set(ix) - set(initial))))
        changed = effects(both)
        joint_row = {
            "flip": both,
            "effect": changed,
            "necessary": [
                m
                for m in MEASURES
                if changed[m] == "rescue"
                and all(x["effect"][m] == "neither" for x in variants.values())
            ],
        }
    methods = {
        "original": direct([]),
        "first": direct(initial),
        "shown": main,
        "hidden": blind,
    }
    return {
        "methods": {
            k: {**v, **flagged(s, ix, labels, v["end"])} for k, v in methods.items()
        },
        "single_flip": variants,
        "double_flip": joint_row,
    }


def summary(data):
    items = [x for case in data.values() for x in case["single_flip"].values()]
    effects = {}
    for category, key in (
        ("known_wrong", False),
        ("known_right", True),
        ("unknown", None),
    ):
        subset = [v for v in items if v["initial_ok"] is key]
        effects[category] = {
            "action": dict(Counter(x["action"] for x in subset)),
            "other": dict(Counter(x["other"] for x in subset)),
            **{
                k: dict(Counter(x["correct"][k] for x in subset))
                for k in ("base", "flipped", "blind")
            },
        }
    methods = {}
    for k in ("original", "first", "shown", "hidden"):
        values = [v["methods"][k] for v in data.values()]
        methods[k] = {
            **{m: dict(Counter(x["grade"][m] for x in values)) for m in MEASURES},
            **{
                f: sum(len(x[f] or []) for x in values)
                for f in ("true_removed", "unknown_removed", "extra_kept")
            },
            "disagree": sum(
                None not in x["end"] and x["end"][0] != x["end"][1] for x in values
            ),
        }
    return {
        "variants": effects,
        "methods": methods,
        "changes": {m: dict(Counter(x["effect"][m] for x in items)) for m in MEASURES},
        "both_required": {
            m: sorted(
                k
                for k, c in data.items()
                if c["double_flip"] and m in c["double_flip"]["necessary"]
            )
            for m in MEASURES
        },
    }


def score(rows):
    all_slots, _, plans, labels = previous.previous.archive()
    slots = {k: ix for k, ix in all_slots.items() if ix}
    result = paths(rows, slots)
    ids, table = book()
    records = {
        k: {
            "case": ids.get(k, k[:4]),
            **case(k, ix, plans[k]["B1"], labels, result, table),
        }
        for k, ix in sorted(slots.items())
    }
    need(
        len(records) == 33
        and sum(len(c["single_flip"]) for c in records.values()) == 43
    )
    return {
        "cases": records,
        "summary": summary(records),
        "issues": dict(Counter(r["issue"] for r in rows.values())),
    }


def recover(root):
    rows = q.execute(root)
    return {
        "rows": rows,
        "score": score(rows),
        "usage": usage.costs(root / "forks286a", rows),
    }


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(obj["rows"]) == obj["score"])
    return obj


def verify_dropped(root):
    """Inspect revision alignment separately from the main result. Never fill in a missing action."""
    data = check()
    papers, batch = q.prepare(root)
    jobs, _, _, sign = batch
    need(sign == q.SIGN)
    failed = []
    for j, row in data["rows"].items():
        if not row["issue"]:
            continue
        name, arm, _ = jobs[j]
        d = root / "forks286a" / j
        raw = h.decode((d / "events.jsonl").read_bytes(), d, False)["result"]
        need(row["issue"] == "content" and arm == "two")
        items = raw["items"]
        need([v["index"] for v in items] == [1, 2])
        clean = {
            "items": [
                {k: v for k, v in item.items() if k != "revision"} for item in items
            ]
        }
        parsed = q.s.number.repair(papers[name], clean, "Q")
        need([v[0] for v in parsed["quotes"]] == [2, 3])

        def agree(indices, items=items):
            return all(
                (v["revision"] == "same") == ((i == 2) == v["move"])
                for i, v in zip(indices, items, strict=True)
            )

        need(agree((1, 2)) and not agree((2, 3)))
        failed.append(j)
    return failed
