"""Measure potential V4 controls. Counts and digests cannot stand in for replies."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

import yaml

from scripts import harness_session as h
from scripts import v4_query_outcomes as q
from triage.lifecycle import load_boutique_v4

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "docs/RPC_ARCHIVE_COVERAGE.json"
KINDS = ("net_delay", "net_loss")
FIELDS = {"at", "duration", "n", "op"}
COUNTS = {"digest", "lines", "bytes"}


def check(ok):
    if not ok:
        raise ValueError("unexpected archive coverage data")


def templates():
    sizes = {}
    for file in ("kubernetes-manifests-v0.10.3.yaml", "ambient-v4.yaml"):
        for doc in yaml.safe_load_all(
            (ROOT / "boutique" / file).read_text(encoding="utf8")
        ):
            if doc and doc["kind"] == "Deployment":
                key = doc["metadata"]["name"]
                check(key not in sizes)
                sizes[key] = doc["spec"].get("replicas")
    check(
        len(sizes) == 15
        and all(v is None or (type(v) is int and v == 1) for v in sizes.values())
    )
    return sizes


def cohort(names, pods, answer):
    # Network labels are used only to count coverage after the run.
    counts = {name: Counter() for name in names}
    target = defaultdict(list)
    for name in pods:
        group = q.base(name)
        check(group in counts)
        counts[group][name.rsplit("-", 2)[1]] += 1
    for fault in [answer, *answer.get("also", [])]:
        if fault["mechanism"] == "network":
            name = fault["object"]["name"]
            check(name in counts and fault["type"] in KINDS)
            target[name].append(1 + KINDS.index(fault["type"]))
    return sorted([[sorted(r.values()), sorted(target[g])] for g, r in counts.items()])


def verify_job(rows, pods):
    opened = set()
    for r in rows:
        # Stop on format changes, e.g. if the recorder starts retaining response text.
        check(set(r) in (FIELDS, FIELDS | COUNTS))
        if "digest" in r:
            check((r["bytes"] > 0) == (r["lines"] > 0))
            if r["op"].startswith("logs ") and r["lines"] > 0:
                opened.add(r["op"].split()[1])
    return opened == pods


def export(lab):
    records = q.load(lab)
    cases = {case["id"]: case["answer"] for case in load_boutique_v4()}
    check(records.keys() == cases.keys())
    sizes = templates()
    public = h.get(q.FILE)
    matches = 0
    for entry in h.get(lab / "roster.json"):
        key = entry["case"]
        scene = lab / entry["slot"]
        q.tickets.window(q.tickets.read_ticket(scene), h.get(scene / "obs.json"))
        pods, jobs = records[key]
        check(q.anonymize(pods, jobs) == public[key])
        matches += sum(verify_job(rows, pods) for rows in jobs.values())
    return {
        "tables": sorted(
            cohort(sizes, pods, cases[key]) for key, (pods, _) in records.items()
        ),
        "matching_log_sets": matches,
    }


def category(revisions):
    if not revisions:
        return "missing"
    if max(revisions) > 1:
        return "same_revision"
    return "different_only" if len(revisions) > 1 else "single"


def queries():
    data = h.get(q.FILE)
    q.summarize(data)
    totals = defaultdict(lambda: [0] * 4)
    log_groups = Counter()
    pod_tables = Counter()
    for jobs in data.values():
        for author, rows in jobs.items():
            opened = defaultdict(set)
            issued, nonempty = set(), set()
            for r in rows:
                op = r[1]
                issued.add(op)
                totals[op][0] += 1
                if r[8] > 0:
                    totals[op][1] += 1
                    nonempty.add(op)
                    if op == "logs":
                        check(r[9] == "listed" and r[5] > 0)
                        opened[r[5]].add(r[4])
                    if op == "pods" and r[2] == 1:
                        pod_tables[str(r[8])] += 1
            for op in issued:
                totals[op][2] += 1
                totals[op][3] += int(op in nonempty)
            log_groups[author] += len(opened)
            log_groups[author + "_multiple"] += sum(
                len(names) > 1 for names in opened.values()
            )
    return {
        "calls_and_sessions": dict(totals),
        "log_groups": dict(log_groups),
        "pod_tables": dict(pod_tables),
    }


def summarize(data):
    check(type(data) is dict and set(data) == {"matching_log_sets", "tables"})
    matches = data["matching_log_sets"]
    check(type(matches) is int and 0 <= matches <= 68)
    tables = data["tables"]
    check(type(tables) is list and len(tables) == 34)
    groups, targets, kinds, table_counts = Counter(), Counter(), Counter(), Counter()
    for table in tables:
        check(type(table) is list and len(table) == 15)
        statuses, net = set(), set()
        for cell in table:
            check(type(cell) is list and len(cell) == 2)
            rev, labels = cell
            check(type(rev) is list and all(type(n) is int and n > 0 for n in rev))
            check(
                type(labels) is list
                and all(type(n) is int and 1 <= n <= len(KINDS) for n in labels)
            )
            status = category(rev)
            groups[status] += 1
            groups["pods"] += sum(rev)
            statuses.add(status)
            for tag in labels:
                kinds[KINDS[tag - 1]] += 1
                targets[status] += 1
                net.add(status)
        for cohort_name, seen in (("all", statuses), ("network", net)):
            if seen:
                table_counts[cohort_name] += 1
                for status in ("same_revision", "different_only"):
                    table_counts[cohort_name + "_" + status] += int(status in seen)
    return dict(
        defaults=sum(v is None for v in templates().values()),
        groups=dict(groups),
        tables=dict(table_counts),
        targets=dict(targets),
        kinds=dict(kinds),
        matching_log_sets=matches,
        **queries(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Private original V4 run directory")
    args = parser.parse_args()
    data = h.get(FILE)
    report = summarize(data)
    if args.verify:
        check(h.encode(export(args.verify)) == h.encode(data))
    print(h.encode(report))


if __name__ == "__main__":
    main()
