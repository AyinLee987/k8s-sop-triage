"""R219. Earlier evidence can inform review, never veto a new log read."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import rollout_log_review as replay
from scripts import v4_query_outcomes as q

h, require, events = q.h, q.require, q.events
DOC = q.FILE.with_name("LOG_SCOPE_RETRY.json")
CASES = q.tickets.CASES


def notice(prior, cmd):
    """The candidate command ends at start time, before duration or result."""
    n, kind, argc, _, name, _, _ = cmd
    if (kind, argc) != ("logs", 3):
        return None
    last = next(
        (r for r in reversed(prior) if r[1:3] == ["logs", 2] and r[4] == name), None
    )
    if last is None:
        return None
    i = last[0]
    require(1 <= i < n and len(prior) == n - 1)
    if q.timing(last, cmd) != "later":
        return {"earlier": i, "uncertain": True}
    between = prior[i:]
    outside, failed = last[9] == "outside", last[8] < 0
    return {
        "earlier": i,
        "uncertain": False,
        "gap_ms": cmd[6] - last[6] - last[7],
        "table_read": any(v[1] in {"pods", "events"} for v in between),
        "same_target": any(v[4] == name for v in between),
        "alternate_ready": any(
            v[1] == "logs"
            and v[4] != name
            and last[5]
            and v[5] == last[5]
            and v[8] > 0
            and q.timing(v, cmd) == "later"
            for v in prior
        ),
        "flags": {
            "all": True,
            "outside": outside,
            "failed": failed,
            "both": outside and failed,
        },
    }


def pairs():
    history = h.get(q.FILE)
    out = []
    for case in CASES:
        for author in ("sol", "astra"):
            rows = history[case][author]
            require([x[0] for x in rows] == list(range(1, len(rows) + 1)))
            for j, row in enumerate(rows):
                info = notice(rows[:j], row[:7])
                if info is None:
                    continue
                earlier = rows[info["earlier"] - 1]
                require(earlier[9] == row[9])
                out.append(
                    {
                        "case": case,
                        "author": author,
                        "later": j + 1,
                        "last": j + 1 == len(rows),
                        "slots_left": events.LIMIT - j - 1,
                        "full": len(rows) == events.LIMIT,
                        "before": earlier[8],
                        "after": row[8],
                        **info,
                    }
                )
    return out


def load(lab):
    frozen = h.get(q.FILE)
    grades = q.gradebook()
    records = {}
    for entry in h.get(lab / "roster.json"):
        case = entry["case"]
        if case not in CASES:
            continue
        ticket = q.tickets.read_ticket(lab / entry["slot"])
        require(case not in records and set(entry["seats"]) == set(events.MODELS))
        jobs = {}
        for model, seat in entry["seats"].items():
            folder = lab / "seats" / seat
            q.tickets.verify_bytes(ticket.encode(), folder / "ticket.sha")
            key = events.MODELS[model]
            jobs[key] = q.network.calls(folder, grades[case, key])
        require(q.anonymize(q.pod_table(ticket), jobs) == frozen[case])
        records[case] = jobs
    require(records.keys() == set(CASES))
    return records


def contrast(a, b):
    if "digest" not in a or "digest" not in b:
        return "unknown"
    if a["digest"] == b["digest"]:
        require(a["bytes"] == b["bytes"] and a["lines"] == b["lines"])
        return "same"
    if a["lines"] == b["lines"]:
        return "different_equal_rows"
    return "fewer" if a["lines"] > b["lines"] else "more"


def frozen(source):
    inspect = events.query.query
    pods = {
        p["metadata"]["name"]: [c["name"] for c in p["spec"]["containers"]]
        for p in source["resources"]["pods"]
    }
    names = {
        r["name"]
        for e in events.unique(source["resources"]["events"])
        if (r := e["involvedObject"])["kind"] == "Pod"
        and r["namespace"] == source["namespace"]
    }
    missing = sorted(names - pods.keys())
    result = []

    def compare(tag, name, container, first):
        a, left = inspect(source, {"command": "logs " + name + first})
        b, right = inspect(source, {"command": "logs " + name + " " + container})
        require(a == (tag == "narrow") and b == (tag != "absent"))
        if not a:
            require(left == events.query._MISSING)
        if not b:
            require(right == events.query._MISSING)
        result.append(
            {
                "kind": tag,
                "ok": b,
                "empty": b and right == "(no rows)",
                "same": left == right if a and b else None,
            }
        )

    for name in missing:
        siblings = [p for p in pods if q.base(name) and q.base(name) == q.base(p)]
        require(len(siblings) == 1)
        for c in pods[siblings[0]]:
            compare("absent", name, c, "")
    for name, containers in sorted(pods.items()):
        require("absent-control" not in containers)
        for c in containers:
            compare("narrow", name, c, "")
            compare("repair", name, c, " absent-control")
    return {"absent_names": len(missing), "pods": len(pods), "rows": result}


def collect(lab, home):
    book = load(lab)
    history = []
    for row in pairs():
        if row["uncertain"]:
            continue
        log = book[row["case"]][row["author"]]
        a, b = (log[row[k] - 1] for k in ("earlier", "later"))
        history.append(
            [row["case"], row["author"], row["earlier"], row["later"], contrast(a, b)]
        )
    return {
        "pairs": history,
        "snapshots": {k: frozen(replay.material(home, k)) for k in events.FROZEN},
    }


def summary(data):
    rows = pairs()
    cases = [v for v in rows if not v["uncertain"]]
    stats = Counter()
    stats["uncertain"] = len(rows) - len(cases)
    first = {}
    for v, rec in zip(cases, data["pairs"], strict=True):
        require(rec[:4] == [v[k] for k in ("case", "author", "earlier", "later")])
        require(rec[4] in {"unknown", "same", "different_equal_rows", "fewer", "more"})
        require((rec[4] == "unknown") == (min(v["before"], v["after"]) < 0))
        stats[rec[4]] += 1
        stats[v["author"]] += 1
        for k, emit in v["flags"].items():
            if emit:
                stats[
                    k
                    + (
                        "_no_summary"
                        if v["after"] < 0
                        else "_empty"
                        if not v["after"]
                        else "_nonempty"
                    )
                ] += 1
        if v["flags"]["both"]:
            first.setdefault(v["case"] + "_" + v["author"], v["later"])
            for name in (
                "full",
                "last",
                "alternate_ready",
                "same_target",
                "table_read",
            ):
                stats[name] += v[name]
    require(data["snapshots"].keys() == events.FROZEN.keys())
    sample = Counter()
    for block in data["snapshots"].values():
        sample.update(pods=block["pods"], absent_names=block["absent_names"])
        for v in block["rows"]:
            code = v["kind"]
            sample[code] += 1
            sample[code + "_ok"] += v["ok"]
            sample[code + "_nonempty"] += v["ok"] and not v["empty"]
            sample[code + "_same"] += v["same"] is True
    return {"history": stats, "first": first, "snapshots": sample, "details": cases}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--archives", nargs=2, type=Path)
    args = ap.parse_args()
    data = h.get(DOC)
    require(
        h.digest(data)
        == "431b64e8dadba99850cc33fa3f57723d91016aa7cda1ac506a637d97b59453b1"
    )
    if args.archives:
        require(h.digest(collect(*args.archives)) == h.digest(data))
    print(h.encode(summary(data)))
