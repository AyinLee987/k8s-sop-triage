"""R298. Score only the selected service and request, independently of the coverage notes."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import mixed_exclusion as m

h, need = m.h, m.need
DOC = Path(__file__).resolve().parents[1] / "docs" / "MIXED_EXCLUSION.json"
DIGEST = "8497d6d9533c16b7bee69b4b664cd8de90e30aba9957c146dc86f9e191c80fbc"
VOTES = {"00", "01", "10", "11"}


def readings(data):
    panels = data["panels"]
    need(len(panels) == 2 and all(p.keys() == data["blind"].keys() for p in panels))
    need(all(v in VOTES for p in panels for v in p.values()))
    return {j: [p[code] for p in panels] for code, j in data["blind"].items()}


def score(row, votes, target):
    if row is None:
        return {"choice": None, "state": "missing", "useful": False, "target": False}
    choice = row["choice"]
    state = "pass"
    if not choice:
        need(not votes)
        state = "skip"
    else:
        need(len(votes) == 2)
        if votes[0] != votes[1]:
            state = "disagreement"
        elif votes[0] != "11":
            state = "insufficient"
    return {
        "choice": choice,
        "state": state,
        "useful": state == "pass",
        "target": state == "pass" and choice == target,
    }


def compare(x, y, key):
    if any(z["state"] == "missing" for z in (x, y)):
        return "missing"
    if x[key] == y[key]:
        return "both" if x[key] else "neither"
    return "gain" if y[key] else "loss"


def derive(data):
    pool = m.selection()
    jobs, orders = m.design(pool)
    need(data["jobs"] == jobs and data["rows"].keys() == jobs.keys())
    rows = data["rows"]
    need(
        data["blind"]
        == m.shuffle(
            [j for j, v in rows.items() if v["marks"] and v["marks"]["choice"]]
        )
    )
    votes = readings(data)
    targets = {s: t for s, t, reason, *_ in m.prev.review.REVIEW if reason == "object"}
    need(set(targets) == m.prev.u.TARGETS and set(targets) <= pool.keys())
    out = {}
    info = {arm: Counter() for arm in m.STEP}
    for j, (s, arm, rep) in jobs.items():
        stats = info[arm]
        desc = rows[j]
        if desc["usage"]:
            stats.update(
                dict(zip(("input", "output", "cached"), desc["usage"], strict=True))
            )
        record = desc["marks"]
        need((record is None) == bool(desc["issue"]))
        if record is not None:
            names = m.order(orders[s], rep)
            need(record["choice"] in names or not record["choice"])
            need(type(record["complete"]) is type(record["before"]) is bool)
            need(type(record["notes"]) is int and type(record["length"]) is int)
            need(
                all(
                    re.fullmatch("[0-9a-f]{64}", record[k])
                    for k in ("hash", "notes_hash")
                )
            )
            if record["complete"]:
                need(record["notes"] == (0 if arm == "direct" else len(names)))
            stats["noncompliant"] += not record["complete"]
            stats["order_issue"] += not record["before"]
            stats["length_over"] += record["length"] > 800
            stats["first_option"] += names[0] == record["choice"]
        v = score(record, votes.get(j, []), targets.get(s))
        stats[v["state"]] += 1
        out.setdefault(s, {}).setdefault(arm, {})[str(rep)] = v
    other = Counter()
    changes = Counter()
    hit = {}
    for s, by_arm in out.items():
        for arm, r in by_arm.items():
            if None not in (r["1"]["choice"], r["2"]["choice"]):
                info[arm]["paired"] += 1
                info[arm]["flips"] += r["1"]["choice"] != r["2"]["choice"]
        if s in targets:
            hit[s] = by_arm
        for rep in ("1", "2"):
            first, second = (by_arm[k][rep] for k in ("direct", "each"))
            if s not in targets:
                other[compare(first, second, "useful")] += 1
                if (
                    first["useful"]
                    and second["useful"]
                    and first["choice"] != second["choice"]
                ):
                    other["different_object"] += 1
            else:
                changes[compare(first, second, "target")] += 1
    a, b = (hit["FV07-r3"][arm] for arm in ("direct", "each"))
    fl = hit["FL04-r3"]
    gain = all(t["target"] for t in b.values()) and not all(
        t["target"] for t in a.values()
    )
    loss = any(compare(fl["direct"][r], fl["each"][r], "target") == "loss" for r in a)
    return {
        "methods": {k: dict(v) for k, v in info.items()},
        "other": dict(other),
        "targets": hit,
        "target_changes": dict(changes),
        "signal": bool(gain and not loss and not changes["missing"]),
    }


def witnesses(root, data):
    """Post hoc pointers to the four target notes. Never used for grading."""
    targets = {s: t for s, t, reason, *_ in m.prev.review.REVIEW if reason == "object"}
    jobs, orders = m.design(m.selection())
    out = {}
    for j, (s, arm, rep) in jobs.items():
        if arm != "each" or s not in targets:
            continue
        folder = root / "mixed298" / j
        v = h.decode((folder / "events.jsonl").read_bytes(), folder, False)["result"]
        names = m.order(orders[s], rep)
        need(m.inspect(v, arm, names) == data["rows"][j]["marks"])
        index = names.index(targets[s])
        note = v["notes"][index]
        need(note["service"] == targets[s])
        scope = note["scope"]
        out[j] = {
            "slot": index + 1,
            "service": targets[s],
            "length": len(scope),
            "sha": h.digest(scope),
            "choice": v["choice"],
        }
    need(len(out) == 4)
    return out


def recover(root):
    data = m.collect(root)
    data["panels"] = [
        h.get(root / "mixed298" / (s + ".json")) for s in ("north", "south")
    ]
    data["summary"] = derive(data)
    data["witness"] = witnesses(root, data)
    return data


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and derive(data) == data["summary"])
    return data


if __name__ == "__main__":
    print(h.encode(check()["summary"]))
