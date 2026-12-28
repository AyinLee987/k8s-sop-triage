"""Audit public candidate transitions on existing sealed RPC decisions. No new model calls."""

import csv
from collections import Counter

from scripts.harness_session import digest
from scripts.p0_reachability import compatible
from scripts.p0_rpc_trial import execute, request

# First digit in each pair is "allowed", second is "retained".
CHANGE = {
    "0000": "stay_out",
    "0001": "reintroduced",
    "0100": "removed_old",
    "0101": "still_extra",
    "1000": "passive_match",
    "1001": "add_at_exclusion",
    "1010": "still_missing",
    "1011": "restored",
    "1100": "pruned",
    "1101": "late",
    "1110": "new_omission",
    "1111": "stay_in",
}


def transition(prev, keep, now, chosen):
    if not set(now) <= set(prev):
        raise ValueError("allowed set expanded")
    result = {}
    for key in "BHQR":
        bits = "".join(str(int(key in pool)) for pool in (prev, keep, now, chosen))
        result[key] = CHANGE[bits]
    return result


def _group(first, action):
    if not first:
        return "root"
    if action == first:
        return "free"
    return "after_stop" if action == "stop" else "other_first"


def nodes(data, initial, paths):
    seen = {}
    for i, path in paths:
        obs, cards = data[i]
        history = path["history"]
        reads = [s["read"] for s in history]
        if path["initial"] != obs or any(
            s["value"] != cards[s["read"]] for s in history
        ):
            raise ValueError("observation differs")
        previous = None
        for n, out in enumerate([*history, path["submitted"]]):
            raw = request(obs, path["menus"], history[:n])
            identity = digest(raw)
            prefix = reads[:n]
            key = i, tuple(prefix)
            allowed = "".join(sorted(compatible(obs, cards, prefix)))
            row = {
                "sample": i,
                "depth": n,
                "first": prefix[0] if prefix else "",
                "second": prefix[1] if n == 2 else "",
                "group": _group(prefix[0] if prefix else "", initial[i]["action"]),
                "allowed": allowed,
                "keep": out["keep"],
                "lead": out["lead"],
                "submitted": n == len(reads) if n else initial[i]["action"] == "stop",
            }
            if n == 0:
                if any(out[k] != initial[i][k] for k in ("keep", "lead")):
                    raise ValueError("inconsistent starting choice")
                row.update(dict.fromkeys("BHQR", ""))
            else:
                row.update(
                    transition(
                        previous["allowed"], previous["keep"], allowed, row["keep"]
                    )
                )
            if seen.setdefault(key, (identity, row)) != (identity, row):
                raise ValueError("inconsistent shared prefix")
            previous = row
    return [seen[k][1] for k in sorted(seen)]


def audit(root):
    data, initial, paths, _ = execute(root, audit=True)
    rows = nodes(data, initial, paths)
    if (
        Counter(r["depth"] for r in rows) != {0: 36, 1: 108, 2: 58}
        or sum(r["submitted"] for r in rows) != 117
    ):
        raise ValueError("incomplete archive")
    return rows


def summary(rows):
    groups = {}
    for group in ("root", "free", "other_first", "after_stop"):
        entries = [r for r in rows if r["group"] == group]
        changes = (
            Counter(r[c] for r in entries for c in "BHQR")
            if group != "root"
            else Counter()
        )
        errors = [r for r in entries if r["keep"] != r["allowed"]]
        groups[group] = {
            "samples": len({r["sample"] for r in entries}),
            "states": len(entries),
            "errors": len(errors),
            "terminal_errors": sum(r["submitted"] for r in errors),
            "changes": dict(changes),
        }
    return groups


def publish(rows, stream):
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    import argparse
    import sys
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    publish(audit(args.archive), sys.stdout)
