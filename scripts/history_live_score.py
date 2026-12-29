"""R201. Audit the four predeclared treatments without pooling repeated grades."""

from pathlib import Path
from random import Random

from scripts import history_live as t
from scripts import history_revision_score as prior

h, require = t.h, t.require
ARMS = ("O", "A", "D", "E")
ROOT = Path(__file__).resolve().parents[1] / "docs"


def schedule(state):
    require(t.identities().keys() == state.keys())
    for info in state.values():
        require(
            info.keys() == {"state", "eligible"}
            and info["state"] in ("complete", "unstructured", "timeout")
        )
        ids = info["eligible"]
        require(
            type(ids) is list
            and all(type(i) is int and i > 0 for i in ids)
            and sorted(set(ids)) == ids
        )
        require(not ids or info["state"] == "complete")
    keys = sorted(s for s, p in state.items() if p["state"] == "complete")
    Random(t.SEED).shuffle(keys)
    return t.numbered([[s, "open", 1] for s in keys])


def alert_ids(state, review):
    keys = schedule(state)
    require(keys.keys() == review.keys())
    cues = {s: [] for s in state}
    for k, (s, _, _) in keys.items():
        if review[k]["issue"]:
            continue
        alerts = review[k]["marks"]
        require(type(alerts) is list)
        for a in alerts:
            require(type(a) is list and len(a) == 3)
            part, i, loc = a
            require(
                type(i) is int
                and ((part == "body" and i == 0) or (part == "list" and i > 0))
            )
            if loc is None:
                continue
            require(
                type(loc) is list
                and len(loc) == (2 if part == "body" else 3)
                and all(type(z) is int and z >= 0 for z in loc)
            )
            require(8 <= loc[-1] - loc[-2] <= 220)
            if part == "body" or i in state[s]["eligible"]:
                cues[s].append({"section": part, "index": i})
    return cues


def summarize(data):
    require(data.keys() == {"papers", "review", "editor", "grade"})
    state = data["papers"]
    names = t.identities()
    costs = {phase: prior.cost(data[phase]) for phase in ("review", "editor", "grade")}
    eligible = {s: x["eligible"] for s, x in state.items()}
    cues = alert_ids(state, data["review"])
    actions = {
        k: x["marks"] if not x["issue"] else [] for k, x in data["editor"].items()
    }
    routes = t.decisions(eligible, cues, actions)
    jobs = t.grade_jobs(
        {s: v for s, v in routes.items() if state[s]["state"] != "timeout"}
    )
    require(
        jobs.keys() == data["grade"].keys() and sum(len(d) for d in data.values()) <= 48
    )
    reads = {}
    for k, (s, move, r) in jobs.items():
        reads[s, tuple(move), r] = prior.judge(names[s][0], data["grade"][k]["marks"])
    outcomes = []
    for r in (1, 2):
        groups = {}
        for arm in ARMS:
            groups[arm] = {
                s: (
                    {"success": False, "strict": False, "extra": 0}
                    if state[s]["state"] == "timeout"
                    else reads[s, tuple(v[arm]), r]
                )
                for s, v in routes.items()
            }
        outcomes.append(
            {
                "vs_original": {
                    a: prior.compare(groups["O"], g) for a, g in groups.items()
                },
                "strict": {
                    a: prior.compare(groups["O"], g, "strict")
                    for a, g in groups.items()
                },
                "vs_plain": {
                    a: prior.compare(groups["A"], groups[a]) for a in ("D", "E")
                },
                "passes": {
                    arm: [s for s, x in g.items() if x and x["success"]]
                    for arm, g in groups.items()
                },
            }
        )
    return {
        "cost": costs,
        "routes": routes,
        "reads": outcomes,
        "edits": len(jobs) // 2 - sum(p["state"] != "timeout" for p in state.values()),
        "timeout": sorted(s for s, x in state.items() if x["state"] == "timeout"),
    }


def main():
    results = h.get(ROOT / "HISTORY_LIVE.json")
    print(h.encode(summarize(results["sessions"])))


if __name__ == "__main__":
    main()
