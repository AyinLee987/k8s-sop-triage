"""R214. Separate intent, delivery order, joined calls, and actual service priorities."""

import argparse
import math
import re
from collections import Counter
from pathlib import Path

from scripts import probe_page_trial as trial

h, old, require = trial.h, trial.old, trial.require
DOC = old.DOC.with_name("PROBE_PAGES.json")
SIGN = "490a378fbc45ff85c67ef15c7d70dab5d0d628798efddb39827d67ff39e4827e"
SWITCH = (5, 10)


def recover(folder):
    jobs, data, sign = trial.prepare()
    require(sign == SIGN == h.get(folder / "freeze.json"))
    rows = {
        k: trial.session(folder / k, data[k], a, audit=True)
        for k, (_, a, _) in jobs.items()
    }
    require(h.digest(rows) == h.digest(h.get(folder / "summary.json")))
    return rows


def check(record, arm, *, budget=2, validate=trial.validate):
    require(type(budget) is int and budget in (1, 2))
    require(set(record) == {"events", "size", "calls", "issue", "usage", "answer"})
    require(re.fullmatch("[a-f0-9]{64}", record["events"]))
    require(type(record["size"]) is int and record["size"] >= 0)
    issue = record["issue"]
    require(issue in {"", "answer", "budget", "events", "receipts", "timeout", "exit"})
    if issue:
        require(record["answer"] is None)
    else:
        validate(record["answer"], arm)
    u = record["usage"]
    if u is None:
        require(issue in {"events", "timeout", "exit"})
    else:
        require(set(u) == {"tokens", "output", "cached", "seconds"})
        require(
            all(type(u[k]) is int and u[k] >= 0 for k in ("tokens", "output", "cached"))
        )
        require(u["tokens"] >= u["cached"] + u["output"])
        require(
            type(u["seconds"]) in (float, int)
            and math.isfinite(u["seconds"])
            and u["seconds"] >= 0
        )
    calls = record["calls"]
    require(type(calls) is list and (len(calls) > budget) == (issue == "budget"))
    require(sum(bool(c.get("ok")) for c in calls) <= budget)
    used = set()
    last = 1
    for row in calls:
        require(set(row) == {"issued", "ok", "start", "end", "batch"})
        n = row["issued"]
        require(type(row["ok"]) is bool and (type(n) is int or n is None))
        require(not row["ok"] or n in (1, 2))
        s, e, b = row["start"], row["end"], row["batch"]
        require(all(type(v) is int for v in (s, e, b)))
        require(2 <= b <= s < e and last < s and not used.intersection({s, e}))
        used.update((s, e))
        last = s
    require(all(c["batch"] == c["start"] or c["batch"] not in used for c in calls))


def trace(record, menu):
    require(menu in trial.MENUS)
    calls = record["calls"]
    submitted = [
        menu[r["issued"] - 1] if r["issued"] in (1, 2) else "invalid" for r in calls
    ]
    arrivals = sorted(
        (r["end"], k) for r, k in zip(calls, submitted, strict=True) if r["ok"]
    )
    got = [k for _, k in arrivals]
    joint = len(calls) > 1 and (
        calls[1]["start"] < calls[0]["end"] or calls[1]["batch"] == calls[0]["batch"]
    )
    first = submitted[0] if submitted else "none"
    kind = "none"
    if joint:
        kind = "joint"
    elif calls:
        kind = first if calls[0]["ok"] else "invalid"
    return {
        "issued": first,
        "first": kind,
        "received": got[0] if got else "none",
        "P": "P" in got,
        "second_P": len(calls) == 2 and not joint and (kind != "P") and "P" in got,
        "both": set(got) == set("PO"),
        "requests": len(calls),
        "pages": len(got),
        "rejected": len(calls) - len(got),
        "repeat": len(got) > len(set(got)),
    }


def grade(i, arm, menu, record, ref):
    check(record, arm)
    view = trace(record, menu)
    result = {"trace": view, "issue": record["issue"]}
    if record["issue"]:
        return result
    answer = record["answer"]
    item = old.assess(
        i, ref, "R" if view["P"] else "N", {"slow": [-1] * 6, **answer, "first": "无"}
    )
    routes = item["routes"]
    states = {lane: v["state"] for lane, v in routes.items()}
    network = sum(answer[f]["network"] for f in old.LANES)
    result.update(
        states=states,
        choices={lane: v["lead"] for lane, v in routes.items()},
        opposite=sum(v["other_lane"] for v in routes.values()),
        network=network,
        fields=item["fields"] if arm == "C" else {},
    )
    if i in SWITCH:
        result["switch_leads"] = not network and set(states.values()) == {"hit"}
        result["switch_first"] = view["first"] == "P" and result["switch_leads"]
    return result


def tally(cells, arm, menu):
    out = Counter()
    for (i, a, m), row in cells.items():
        if (a, m) != (arm, menu):
            continue
        out["n"] += 1
        for key, v in row["trace"].items():
            if type(v) is str:
                out[key + "_" + v] += 1
            else:
                out[key] += int(v)
        if row["issue"]:
            out["issue_" + row["issue"]] += 1
            continue
        out.update(row["states"].values())
        out.update(row["fields"])
        for k in ("switch_leads", "switch_first", "opposite", "network"):
            if k == "network" and arm == "C":
                continue  # Already included in fields for counts.
            out[k] += int(row.get(k, 0))
        if i == 3:
            out["corrected_A"] += row["states"]["A"] == "hit" and not row["network"]
    return out


def pairs(cells):
    stable = {}
    for a in trial.ARMS:
        both = [
            i
            for i in range(2, 14)
            if all(cells[i, a, m]["trace"]["first"] == "P" for m in trial.MENUS)
        ]
        stable[a] = both
    changes = {
        a: sorted(set(stable[a]) - set(stable[b])) for a, b in (("G", "C"), ("C", "G"))
    }
    follow = all(
        cells[i, "G", m].get("switch_first") for i in SWITCH for m in trial.MENUS
    )
    return {"both_first": stable, "unique": changes, "follow": follow}


def summary(rows):
    jobs, _, sign = trial.prepare()
    require(sign == SIGN and rows.keys() == jobs.keys())
    refs = trial.t.snap.report()
    cells = {
        (i, a, m): grade(i, a, m, rows[k], refs[i - 2]) for k, (i, a, m) in jobs.items()
    }
    stats = {a + m: tally(cells, a, m) for a in trial.ARMS for m in trial.MENUS}
    times = [r["usage"] for r in rows.values() if r["usage"]]
    usage = {
        k: round(sum(u[k] for u in times), 3)
        for k in ("tokens", "output", "cached", "seconds")
    }
    usage.update(size=sum(r["size"] for r in rows.values()), with_usage=len(times))
    usage["input"] = usage["tokens"] - usage["output"]
    return {
        "counts": stats,
        "pairs": pairs(cells),
        "usage": usage,
        "windows": [
            {a + m: cells[i, a, m] for a in trial.ARMS for m in trial.MENUS}
            for i in range(2, 14)
        ],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "fb97dc70e43d739f6ab9d51d82e08fc5fc3c010fe926e495fe20b7345828a6b2"
    )
    if args.runs:
        require(h.digest(recover(args.runs.resolve())) == h.digest(raw))
    print(h.encode(summary(raw)))
