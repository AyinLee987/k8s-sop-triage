"""V4 archived server commands: successful retrieval and subsequent coverage are distinct."""

from __future__ import annotations

import argparse
import csv
import re
from collections import Counter
from pathlib import Path

from scripts import cfs_window_audit as tickets
from scripts import event_subject_audit as events
from scripts import harness_session as h
from scripts import network_report_eval as network

FILE = events.FILE.with_name("V4_QUERY_OUTCOMES.json")
require = events.require


def pod_table(ticket):
    """Keep original names. The CPU audit deliberately returns only deployment prefixes."""
    parsed = tickets.parse_pods(ticket)
    lines = ticket.splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("| Pod |"))
    names = [
        line.split("|")[1].strip()
        for line in lines[header + 2 : header + 2 + len(parsed)]
    ]
    require(
        len(names) == len(set(names)) == len(parsed)
        and [base(k) for k in names] == [group for group, _, _ in parsed]
    )
    return set(names)


def base(name):
    match = re.fullmatch(r"(.+)-[a-z0-9]{8,10}-[a-z0-9]{5}", name)
    return match[1] if match else None


def relation(name, pods):
    if name in pods:
        return "listed"
    n = sum(base(p) == name for p in pods)
    return ("short_one" if n == 1 else "short_many") if n else "outside"


def gradebook():
    with network.GRADEBOOK.open(encoding="utf8", newline="") as fp:
        rows = list(csv.DictReader(fp))
    graded = {
        (r["case"], events.MODELS[r["model"]]): {
            k: int(r[k]) for k in ("queries", "errors", "logs", "repeats")
        }
        for r in rows
    }
    require(len(graded) == len(rows) == 68)
    return graded


def load(lab):
    book = gradebook()
    out = {}
    for entry in h.get(lab / "roster.json"):
        case = entry["case"]
        require(case not in out and set(entry["seats"]) == set(events.MODELS))
        ticket = tickets.read_ticket(lab / entry["slot"])
        pods = pod_table(ticket)
        jobs = {}
        for model, seat in entry["seats"].items():
            folder = lab / "seats" / seat
            tickets.verify_bytes(ticket.encode(), folder / "ticket.sha")
            author = events.MODELS[model]
            grade = book[case, author]
            rows = network.calls(folder, grade)
            require(
                sum(r["op"].startswith("logs ") for r in rows) == grade["logs"]
                and len(rows) - len({r["op"] for r in rows}) == grade["repeats"]
            )
            jobs[author] = rows
        out[case] = (pods, jobs)
    require(len(out) == 34)
    return out


def anonymize(pods, jobs):
    # Assign arbitrary per-case integers. Equal raw commands or names preserve their joins.
    commands, names, groups = {}, {}, {}

    def index(table, key):
        return table.setdefault(key, len(table) + 1) if key else 0

    def public(row):
        tokens = row["op"].split()
        cmd = tokens[0]
        islog = cmd == "logs"
        require(
            (islog and len(tokens) in (2, 3)) or (not islog and len(tokens) in (1, 2))
        )
        arg = tokens[1] if len(tokens) > 1 else ""
        group = base(arg)
        match = relation(arg, pods) if islog else "resource"
        if match.startswith("short"):
            group = arg
        return [
            row["n"],
            cmd,
            len(tokens),
            index(commands, row["op"]),
            index(names, arg),
            index(groups, group),
            events.ms(row["at"]),
            events.ms(row["duration"]),
            row.get("lines", -1),
            match,
            sum(base(p) == group for p in pods) if group else 0,
        ]

    return {key: [public(r) for r in jobs[key]] for key in ("sol", "astra")}


def timing(failed, other):
    if other[0] > failed[0] and other[6] > failed[6] + failed[7] + events.GUARD_MS:
        return "later"
    if other[0] < failed[0] and failed[6] > other[6] + other[7] + events.GUARD_MS:
        return "prior"
    return "uncertain"


def compare(failed, other):
    if failed[3] == other[3]:
        return "exact"
    if failed[1] == other[1] == "logs":
        if failed[4] == other[4]:
            if failed[2] == 3 and other[2] == 2:
                return "all_instead"
            if failed[2] == 2:
                return "one_instead"
            return "changed_container"
        if failed[5] and failed[5] == other[5]:
            return "expanded" if failed[9].startswith("short") else "other_pod"
    return None


def outcomes(rows, peer):
    opened = set()
    for r in rows:
        i, cmd, arity, op, name, _, _, _, lines, match, count = r
        if lines > 0:
            opened.discard(op)
        if lines >= 0:
            continue
        flags = {"failure", "kind_" + cmd + str(arity), "relation_" + match}
        if op not in opened:
            flags.add("episode")
        opened.add(op)
        if len(rows) == events.LIMIT:
            flags.add("used_limit")
        if i == events.LIMIT:
            flags.add("last_slot")
        if i == len(rows):
            flags.add("last_call")
        for other in rows:
            if other[8] < 0 or not (how := compare(r, other)):
                continue
            when = timing(r, other)
            flags.add(when + "_" + how + ("_empty" if other[8] == 0 else ""))
        if any(o[8] > 0 and op == o[3] for o in peer):
            flags.add("peer_exact")
        if any(o[8] < 0 and op == o[3] for o in peer):
            flags.add("peer_no_digest")
        if any(o[8] < 0 and cmd == o[1] == "logs" and name == o[4] for o in peer):
            flags.add("peer_pod_no_digest")
        if cmd == "logs":
            flags.add("group_size_" + str(count))
            # Disjoint counts. An earlier success dominates an uncertain pair,
            # and only an unambiguous later-only match falls in the last class.
            phase = next(
                (
                    p
                    for p in ("prior", "uncertain", "later")
                    if p + "_other_pod" in flags
                ),
                "none",
            )
            flags.add("alternative_" + phase)
            if len(rows) == events.LIMIT:
                flags.add("log_at_full_budget")
            if i == events.LIMIT:
                flags.add("log_last_slot")
            if i == len(rows):
                flags.add("log_last_command")
        yield i, flags


def summarize(data):
    book = gradebook()
    require(
        {(case, author) for case, job in data.items() for author in job} == set(book)
    )
    stats = {name: Counter() for name in events.MODELS.values()}
    for case, job in data.items():
        for author, rows in job.items():
            grade = book[case, author]
            require(
                [r[0] for r in rows] == list(range(1, grade["queries"] + 1))
                and sum(r[1] == "logs" for r in rows) == grade["logs"]
                and sum(r[8] == -1 for r in rows) == grade["errors"]
                and len(rows) - len({r[3] for r in rows}) == grade["repeats"]
            )
            s = stats[author]
            s["calls"] += len(rows)
            for row in rows:
                require(len(row) == 11 and row[8] >= -1 and row[6] >= 0 and row[7] >= 0)
                require(
                    (
                        row[1] == "logs"
                        and row[9] in ("listed", "short_one", "short_many", "outside")
                    )
                    or (row[1] != "logs" and row[9] == "resource")
                )
                if row[8] >= 0:
                    s[("nonempty_" if row[8] else "empty_") + row[9]] += 1
            issues = list(outcomes(rows, job["astra" if author == "sol" else "sol"]))
            if issues:
                s["seats"] += 1
            if any("relation_outside" in flags for _, flags in issues):
                s["outside_seats"] += 1
                s["outside_seats_at_limit"] += len(rows) == events.LIMIT
            for _, flags in issues:
                s.update(flags)
    return stats


def audit(lab):
    return {k: anonymize(*record) for k, record in load(lab).items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lab", type=Path, nargs="?")
    args = parser.parse_args()
    data = audit(args.lab) if args.lab else h.get(FILE)
    print(h.encode(summarize(data)))


if __name__ == "__main__":
    main()
