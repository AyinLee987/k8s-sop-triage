"""Find evidence for names outside V4 tickets without attributing private intent."""

from __future__ import annotations

import argparse
import re
from collections import Counter
from datetime import datetime
from pathlib import Path

from scripts import event_subject_audit as subjects
from scripts import harness_session as h
from scripts import v4_query_outcomes as previous

FILE = subjects.FILE.with_name("V4_LOG_SUBJECT_HISTORY.json")
require = subjects.require


def contains(text, name):
    return bool(
        re.search(r"(?<![a-zA-Z0-9.-])" + re.escape(name) + r"(?![a-zA-Z0-9.-])", text)
    )


def neighbor(ordered, podsets, name):
    return {
        "nearest": name in podsets[ordered[0]] if ordered else None,
        "any": any(name in podsets[k] for k in ordered) if ordered else None,
        "windows": len(ordered),
    }


def uses(row, name):
    words = row["op"].split()
    return len(words) > 1 and words[1] == name


def available(rows, first, command):
    return [
        r
        for r in rows
        if r["op"] == command
        and r.get("lines", 0) > 0
        and r["n"] < first["n"]
        and subjects.completed(r, subjects.ms(first["at"]))
    ]


def history(lab):
    original = previous.load(lab)
    ledger = h.get(previous.FILE)
    roster = {r["case"]: r for r in h.get(lab / "roster.json")}
    podsets = {k: v[0] for k, v in original.items()}
    times = {
        k: datetime.fromisoformat((lab / r["slot"] / "until").read_text().strip())
        for k, r in roster.items()
    }
    result = []
    for case, (pods, jobs) in original.items():
        require(previous.anonymize(pods, jobs) == ledger[case])
        row = roster[case]
        ticket = previous.tickets.read_ticket(lab / row["slot"])
        group = sorted(
            (k for k, r in roster.items() if r["cluster"] == row["cluster"]),
            key=times.get,
        )
        require(len(group) == len({times[k] for k in group}))
        i = group.index(case)
        before = group[:i][::-1]
        after = group[i + 1 :]
        papers = {}
        for model, seat in row["seats"].items():
            folder = lab / "seats" / seat
            raw = (folder / "answer.md").read_bytes()
            previous.tickets.verify_bytes(raw, folder / "receipt")
            papers[subjects.MODELS[model]] = raw.decode()
        names = {
            r["op"].split()[1]
            for records in jobs.values()
            for r in records
            if r["op"].startswith("logs ") and "digest" not in r
        }
        for name in sorted(names):
            require(name not in pods)
            key = None
            mentions = {}
            prior = {}
            for author, records in jobs.items():
                attempts = [r for r in records if uses(r, name)]
                failed_logs = [
                    r
                    for r in attempts
                    if r["op"].startswith("logs ") and not r.get("digest")
                ]
                if not failed_logs:
                    continue
                first = attempts[0]
                ident = ledger[case][author][first["n"] - 1][4]
                require(key in (None, ident) and ident > 0)
                key = ident
                pages = {
                    cmd: available(records, first, cmd) for cmd in ("events", "pods")
                }
                prior[author] = {
                    cmd: {r["digest"] for r in items} for cmd, items in pages.items()
                }
                paper = papers[author]
                require(contains(paper, name) == (name in paper))
                mentions[author] = {
                    "first": first["n"],
                    "log": failed_logs[0]["n"],
                    "events": [r["n"] for r in pages["events"]],
                    "pods": [r["n"] for r in pages["pods"]],
                    "in_paper": contains(paper, name),
                    "old_event_line": any(
                        contains(line, name) and "旧 Pod" in line and "停止事件" in line
                        for line in paper.splitlines()
                    ),
                }
            matches = (
                {
                    key_: bool(prior["sol"][key_] & prior["astra"][key_])
                    for key_ in ("events", "pods")
                }
                if len(mentions) == 2
                else None
            )
            require((name in ticket) == contains(ticket, name))
            result.append(
                {
                    "case": case,
                    "id": key,
                    "ticket": contains(ticket, name),
                    "earlier": neighbor(before, podsets, name),
                    "later": neighbor(after, podsets, name),
                    "reads": mentions,
                    "matches": matches,
                    "pod_ok": any(
                        r["op"] == "pods " + name and r.get("digest")
                        for records in jobs.values()
                        for r in records
                    ),
                }
            )
    return sorted(result, key=lambda e: (e["case"], e["id"]))


def snapshot(source):
    pods = {item["metadata"]["name"]: item for item in source["resources"]["pods"]}
    namespace = source["namespace"]
    refs = [
        e["involvedObject"]
        for e in subjects.unique(source["resources"]["events"])
        if e["involvedObject"]["kind"] == "Pod"
        and e["involvedObject"]["namespace"] == namespace
    ]
    missing = {r["name"] for r in refs if r["name"] not in pods}
    counter = Counter(pod_names=len(pods), references=len(refs), absent=len(missing))
    for r in refs:
        name = r["name"]
        if name in pods:
            counter[
                "same"
                if r.get("uid") and r["uid"] == pods[name]["metadata"].get("uid")
                else "unconfirmed"
            ] += 1
        else:
            counter["absent_rows"] += 1
    for name in missing:
        counter["single_ok"] += subjects.query.query(
            source, {"command": "pods " + name}
        )[0]
        counter["logs_ok"] += subjects.query.query(source, {"command": "logs " + name})[
            0
        ]
        counter["shared_prefix"] += bool(
            previous.base(name)
            and any(previous.base(p) == previous.base(name) for p in pods)
        )
    return dict(counter)


def collect(lab, root):
    snapshots = {}
    for key, digest in subjects.FROZEN.items():
        source = h.get(root / f"cases{key}/01/source.json")
        require(h.digest(source["resources"]) == digest)
        snapshots[key] = snapshot(source)
    return {"history": history(lab), "snapshots": snapshots}


def summarize(data):
    other = h.get(previous.FILE)
    previous.summarize(other)
    targets = {
        (case, row[4], model)
        for case, job in other.items()
        for model, rows in job.items()
        for row in rows
        if row[8] < 0 and row[1] == "logs"
    }
    seen = set()
    counts = Counter()
    for item in data["history"]:
        case, ident = item["case"], item["id"]
        mentions = item["reads"]
        counts["objects"] += 1
        counts["ticket"] += item["ticket"]
        counts["pod_ok"] += item["pod_ok"]
        for k in ("earlier", "later"):
            link = item[k]
            if not link["windows"]:
                require(link["any"] is None and link["nearest"] is None)
                counts[k + "_missing"] += 1
            else:
                require(type(link["any"]) is bool and type(link["nearest"]) is bool)
                require(not link["nearest"] or link["any"])
                counts[k + "_seen"] += link["any"]
        require((item["matches"] is not None) == (len(mentions) == 2))
        if item["matches"] is not None:
            counts["shared"] += 1
            for cmd in ("events", "pods"):
                counts["matching_" + cmd] += item["matches"][cmd]
        for model, record in mentions.items():
            key = (case, ident, model)
            require(key in targets and key not in seen)
            seen.add(key)
            rows = other[case][model]
            first = next(row for row in rows if row[4] == ident)
            first_log = next(
                row
                for row in rows
                if row[4] == ident and row[1] == "logs" and row[8] < 0
            )
            require(first[0] == record["first"] and first_log[0] == record["log"])
            counts["authors_by_object"] += 1
            counts["paper"] += record["in_paper"]
            counts["old_event_line"] += record["old_event_line"]
            for cmd in ("events", "pods"):
                available = [
                    row[0]
                    for row in rows
                    if row[1] == cmd
                    and row[2] == 1
                    and row[8] > 0
                    and previous.timing(first, row) == "prior"
                ]
                require(record[cmd] == available)
                counts[cmd + "_prior"] += bool(available)
    require(seen == targets)
    require(set(data["snapshots"]) == set(subjects.FROZEN))
    for k, counts_by_key in data["snapshots"].items():
        require(
            counts_by_key["references"]
            == counts_by_key["same"]
            + counts_by_key.get("unconfirmed", 0)
            + counts_by_key["absent_rows"]
        )
        require(
            0
            <= counts_by_key["shared_prefix"]
            <= counts_by_key["absent"]
            <= counts_by_key["absent_rows"]
        )
    return {"v4": counts, "snapshots": data["snapshots"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private", nargs=2, type=Path, metavar=("V4", "ARCHIVE"))
    args = parser.parse_args()
    data = collect(*args.private) if args.private else h.get(FILE)
    print(h.encode(summarize(data)))


if __name__ == "__main__":
    main()
