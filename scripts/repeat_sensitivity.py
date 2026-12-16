"""Replay limited repeat budgets on the frozen V4 learning grades and final run indices only."""

import argparse
import json
import sys
from collections import Counter, defaultdict
from itertools import combinations, permutations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import compare_grades, review_audit
from triage import grading_feedback
from triage.feedback_pairs import transitions
from triage.grading import question

REPEATS = (1, 2, 3)


def _check(rows):
    """Every question crossed each cluster once and had three distinct repeat numbers."""
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("expected a list of repeat records")
    seen = defaultdict(dict)
    clusters = set()
    for row in rows:
        sid, cluster, rep = row.get("question"), row.get("cluster"), row.get("repeat")
        if (
            not isinstance(sid, str)
            or not sid.strip()
            or not isinstance(cluster, str)
            or not cluster.strip()
            or type(rep) is not int
            or rep not in REPEATS
            or type(row.get("tokens")) is not int
            or row["tokens"] < 0
            or type(row.get("passed")) is not bool
            or type(row.get("extra")) is not bool
            or (row["passed"] and row["extra"])
            or rep in seen[sid]
        ):
            raise ValueError("invalid repeat")
        seen[sid][rep] = cluster
        clusters.add(cluster)
    if len(clusters) != 3 or any(set(slots.values()) != clusters for slots in seen.values()):
        raise ValueError("expected a complete three-cluster rotation")
    return len(seen), sorted(clusters)


def _counts(rows):
    failed = [r for r in rows if not r["passed"]]
    return {
        "runs": len(rows),
        "passes": len(rows) - len(failed),
        "failures": len(failed),
        "all_correct": len({r["question"] for r in rows} - {r["question"] for r in failed}),
        "with_extra": sum(r["extra"] for r in rows),
        "tokens": sum(r["tokens"] for r in rows),
    }


def _stop(lookup, order, total):
    selected = []
    for slots in lookup.values():
        for number in order:
            row = slots[number]
            selected.append(row)
            if not row["passed"]:
                break
    counts = _counts(selected)
    return {**counts, "saved_tokens": total - counts["tokens"]}


def _choices(rows, field, values, full):
    lookup = defaultdict(dict)
    for row in rows:
        lookup[row["question"]][row[field]] = row
    fixed = []
    for size in REPEATS:
        for subset in combinations(values, size):
            counts = _counts([r for r in rows if r[field] in subset])
            fixed.append(
                {
                    "size": size,
                    **counts,
                    "missed_questions": counts["all_correct"] - full["all_correct"],
                }
            )
    stopped = [_stop(lookup, order, full["tokens"]) for order in permutations(values)]
    # Keep multiplicities, never emit raw cluster names or let their spelling determine order.
    out = {
        "fixed": sorted(fixed, key=lambda x: tuple(x.values())),
        "stop_on_failure": sorted(stopped, key=lambda x: tuple(x.values())),
    }
    if field == "repeat":
        out["ascending"] = stopped[0]
    return out


def _self_check(rows, *, keep_cluster):
    # Both sides are the SAME observations. Differences can arise solely from re-pairing.
    bounds = transitions(
        [(r["question"], r["cluster"] if keep_cluster else "any", r["passed"], r["passed"]) for r in rows]
    )
    return {k: bounds[k] for k in ("net", "left_only_min", "left_only_max", "right_only_min", "right_only_max")}


def summarize(rows):
    questions, clusters = _check(rows)
    counts = _counts(rows)
    cells = Counter((r["cluster"], r["repeat"]) for r in rows)
    return {
        "questions": questions,
        "runs": counts["runs"],
        "passes": counts["passes"],
        "all_correct": counts["all_correct"],
        "with_extra": counts["with_extra"],
        "total_tokens": counts["tokens"],
        "cluster_sizes_by_repeat": sorted([[cells[c, r] for r in REPEATS] for c in clusters]),
        "repeat": _choices(rows, "repeat", REPEATS, counts),
        "cluster": _choices(rows, "cluster", clusters, counts),
        "self_comparison": {
            "question": _self_check(rows, keep_cluster=False),
            "question_and_cluster": _self_check(rows, keep_cluster=True),
        },
    }


def collect():
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json")
    labels = review_audit.match(list(grades.values()), key)
    if grading_feedback.groups(key).keys() != {grading_feedback.NONE}:
        raise ValueError("expected the original learning cohort")
    batches = compare_grades.checked_batches(key)
    (batch,) = batches.values()
    rows, settings = [], set()
    for code, row in batch.rows.items():
        if (
            row.get("frame") not in ("prod", "none")
            or type(row.get("metrics")) is not bool
            or row.get("prompt_version") != "v4"
            or row.get("noise") != []
        ):
            raise ValueError("incompatible learning indices")
        settings.add((row["frame"], row["metrics"]))
        sid, repeat = question(code), row["repeat"]
        label = labels[f"{sid}-r{repeat}.json"]
        rows.append(
            {
                "question": sid,
                "repeat": repeat,
                "cluster": row.get("cluster"),
                "passed": label["passed"],
                "extra": label["extra"],
                "tokens": batch.tokens[code],
            }
        )
    if len(settings) != 1:
        raise ValueError("mismatched learning settings")
    return {"version": 1, "source": "fixed_learning_grades_and_final_indices", **summarize(rows)}


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        report = collect()
        text = json.dumps(report, allow_nan=False, sort_keys=True, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(text)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OSError):
        cli.error("cannot verify learning grades and final indices or create new output")
    print(json.dumps({k: report[k] for k in ("questions", "runs", "all_correct", "total_tokens")}))


if __name__ == "__main__":
    main()
