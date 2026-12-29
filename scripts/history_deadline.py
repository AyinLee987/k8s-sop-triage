"""R202. Clock update opportunities at the tool boundary, without model calls."""

import csv
import json

from scripts import history_live_score as score
from scripts import v4_query_outcomes as q

h, require, ROOT = score.h, score.require, score.ROOT
ms = q.events.ms
LABELS = score.t.old.AUTHORS
CHECKS = (360, 480, 600)


def collect(lab):
    """Extract only the R201 tool timings and visible progress timestamps."""
    out = {}
    for row in h.get(lab / "roster.json"):
        case = row["case"]
        require(
            case in score.t.CASES
            and case not in out
            and set(row["seats"]) == set(LABELS)
        )
        out[case] = {}
        pair = h.get(lab / row["slot"] / "complete.json")
        require(pair["case"] == case)
        for model, k in row["seats"].items():
            d = lab / "seats" / k
            cli = h.get(d / "cli.json")
            p = pair["pair"][model]
            require(
                p["seat"] == k and cli["model"] == model and cli["effort"] == "high"
            )
            require(
                cli["submitted"] is p["submitted"]
                and cli["timeout"] is (not p["submitted"])
            )
            start = float((d / "opened").read_text())
            if p["submitted"]:
                require(
                    round(float((d / "end").read_text()) - start, 2) == p["elapsed"]
                )
            else:
                require(not (d / "end").exists() and p["elapsed"] == 720)
            calls = q.network.calls(d, p)
            updates = []
            for line in (d / "visible.jsonl").read_text(encoding="utf-8").splitlines():
                event = json.loads(line)
                require(bool(event["note"].strip()))
                updates.append(ms(round(event["time"] - start, 3)))
            out[case][LABELS[model]] = {
                "calls": [
                    [c["n"], ms(c["at"]), ms(c["duration"]), "digest" in c]
                    for c in calls
                ],
                "notes_ms": updates,
            }
    return out


def seat(calls, duration, count, errors, submitted, passed, notes):
    end = ms(duration)
    require(0 < end <= 720000 and (submitted or (end == 720000 and not passed)))
    require(0 < len(calls) == count <= 32)
    times = []
    success = []
    for i, (n, start, dt, ok) in enumerate(calls, 1):
        require(type(n) is int and n == i and type(ok) is bool)
        require(
            type(start) is int
            and type(dt) is int
            and min(start, dt) >= 0
            and start + dt <= end
        )
        times.append(start + dt)
        if ok:
            success.append(start + dt)
    require(success and len(times) - len(success) == errors)
    require(
        all(type(v) is int and 0 <= v <= end for v in notes) and notes == sorted(notes)
    )
    # Completion order can differ from issue order. An empty success still counts.
    return {
        "end": end,
        "last": max(times),
        "ok": max(success),
        "passed": passed,
        "submitted": submitted,
        "tail": end - max(times),
        "notes": notes,
    }


def original():
    with (ROOT / "CODEX_LIVE_V4_FULL.csv").open(encoding="utf-8-sig", newline="") as fp:
        book = list(csv.DictReader(fp))
    calls = h.get(q.FILE)
    all_times = {}
    archive = {}
    for r in book:
        case, author = r["case"], LABELS[r["model"]]
        key = case, author
        require(
            r["submitted"] == "1" and r["effort"] == "high" and key not in all_times
        )
        all_times[key] = ms(r["seconds"])
        if case.startswith(("FL", "FV")):
            require(r["passed"] in ("0", "1"))
            tool = [[c[0], c[6], c[7], c[8] >= 0] for c in calls[case][author]]
            archive[key] = seat(
                tool,
                r["seconds"],
                int(r["queries"]),
                int(r["errors"]),
                True,
                r["passed"] == "1",
                [],
            )
    require(len(all_times) == 68 and len(archive) == 36)
    return archive, all_times


def current(data):
    live = h.get(ROOT / "HISTORY_LIVE.json")
    scans = score.summarize(live["sessions"])["reads"]
    require(set(data) == set(score.t.CASES))
    fresh = {}
    for key, (case, model) in score.t.identities().items():
        author = LABELS[model]
        require(set(data[case]) == set(LABELS.values()))
        d = data[case][author]
        row = live["observations"][case]["workers"][author]
        results = {key in s["passes"]["O"] for s in scans}
        require(
            len(results) == 1
            and d.keys() == {"calls", "notes_ms"}
            and len(d["notes_ms"]) == row["notes"]
        )
        fresh[case, author] = seat(
            d["calls"],
            row["seconds"],
            row["calls"],
            row["failed"],
            row["submitted"],
            results.pop(),
            d["notes_ms"],
        )
    return fresh


def count(entries):
    return [len(entries), len({case for case, _ in entries})]


def cutoff(rows, sec):
    at = sec * 1000
    active = {k: r for k, r in rows.items() if r["end"] > at}

    def group(field):
        return {k: r for k, r in active.items() if r[field] >= at}

    missed = [k for k, r in active.items() if r["last"] < at]
    return {
        "timer": count(active),
        "tool": count(group("last")),
        "successful": count(group("ok")),
        "no_tool_pass": count([k for k in missed if active[k]["passed"]]),
        "no_tool_submit": count([k for k in missed if active[k]["submitted"]]),
    }


def describe(rows):
    longest = max(rows, key=lambda k: rows[k]["tail"])
    return {
        "sessions": count(rows),
        "tail_max_ms": rows[longest]["tail"],
        "longest": list(longest),
        "by_second": {
            str(s + delta): cutoff(rows, s + delta)
            for s in CHECKS
            for delta in (-1, 0, 1)
        },
    }


def audit(data):
    archive, all_times = original()
    fresh = current(data)
    return {
        "full": {
            str(s + delta): count(
                [k for k, t in all_times.items() if t > (s + delta) * 1000]
            )
            for s in CHECKS
            for delta in (-1, 0, 1)
        },
        "archive": describe(archive),
        "fresh": describe(fresh),
        "notes_by_600": {
            f"{c}_{a}": sum(t <= 600000 for t in r["notes"])
            for (c, a), r in fresh.items()
        },
    }


if __name__ == "__main__":
    print(h.encode(audit(h.get(ROOT / "HISTORY_DEADLINE.json"))))
