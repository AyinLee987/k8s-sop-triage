"""R153. Reconcile successful read receipts without restoring missing client boundaries.

Only oncall MCP boundaries increment the local tick. Numbers in between calls
may be missing. No assumption about their type, success or concurrency is made.
"""

import argparse
from collections import Counter
from pathlib import Path

from scripts import harness_session as h
from scripts import incident_blind as blind
from scripts import incident_events as events
from scripts import incident_retry_coverage as retry
from scripts import incident_run as study


def require(ok):
    if not ok:
        raise ValueError("unverified public call audit")


def reconcile(record, rows):
    """Unique signatures only. An incomplete projection never certifies the run."""
    calls = record["calls"]
    require(
        type(rows) is list
        and len(rows) > 0
        and all(
            type(r["issued"]) is int and r["issued"] == i and type(r["ok"]) is bool
            for i, r in enumerate(rows, 1)
        )
    )
    rejected = [r["issued"] for r in rows if not r["ok"]]
    accepted = [r for r in rows if r["ok"]]
    result = {
        "receipts": len(rows),
        "accepted": len(accepted),
        "rejected": rejected,
        "retained": len(calls),
        "all_errors": list(
            dict.fromkeys([*record["issues"], *events.verify(record, rows)])
        ),
        "matches": [],
    }
    if events.verify(record, accepted):
        return {**result, "projection": "unverified"}
    sigs = [events._signature(c) for c in calls]
    if any(n > 1 for n in Counter(sigs).values()):
        return {**result, "projection": "nonunique"}
    linked = dict(zip(sigs, calls, strict=True))
    matches = []
    for r in accepted:
        item = linked[events._signature(r)]
        matches.append([r["issued"], item["batch"], item["start"], item["end"]])
    used = {k for _, _, start, end in matches for k in (start, end)}
    require(len(used) == 2 * len(matches))
    return {
        **result,
        "projection": "unique",
        "matches": matches,
        "elapsed_ticks": max(used, default=0),
        "missing_before_last": max(used, default=0) - len(used),
    }


def verify_case(source, folder):
    public = h.get(folder / "public.json")
    require(h.get(folder / "source.json") == source)
    require(
        public["signature"]
        == h.digest(
            [source, study.prompt_for(source, True), study.cli(folder, paged=True)]
        )
    )
    pairs = list(study.reader.replay(folder, source, paged=True))
    rows = [row for row, _ in pairs]
    ev = public["events"]
    final = h.get(folder / "retrospective.json")["answer"]
    require("final" not in ev and public["lock"] == h.digest([rows, ev, final]))
    original = study.assessment(
        rows, {**ev, "final": final}, public["ms"], public["code"]
    )
    require(original == public["assessment"])
    result = reconcile(ev, rows)
    result.update(queries=original["queries"], issues=original["issues"])
    if result["rejected"]:
        require(result["rejected"] == list(range(7, 15)))
        follow, _ = retry.compare(source, pairs[:32], range(7, 15))
        require(len(follow) == 8 and all(r["outcome"] == "same" for r in follow))
        retained = {r[0] for r in result["matches"]}
        result["replacement"] = [
            [r["rejected"], r["exact"], r["page_lines"], r["exact"] in retained]
            for r in follow
        ]
    return result


def audit(corpus, folder):
    source = study.alias_objects(h.get(corpus))
    study.validate(source)
    return {
        label: verify_case(source, folder / subdir)
        for label, subdir in blind.mapping().items()
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("corpus", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        output = audit(args.corpus.resolve(), args.folder.resolve())
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.error("could not verify private evidence")
    print(h.encode(output))
