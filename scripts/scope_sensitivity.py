"""Compare the actual scope preview to structure-only selections before joining frozen FL assessments."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    claim_scope_audit,
    compare_grades,
    review_audit,
    review_pairs,
    review_queue_audit,
    trajectory_cost,
)
from scripts.trajectory_review import write
from triage import holmes_io, trajectory, wording

_POLICIES = ("shape", "trial", "secondary")


def _require(ok):
    if not ok:
        raise ValueError("inconsistent scope selection")


def select(raw):
    """Return positions only. Neither a filename nor any grader data is available."""
    trace = trajectory.review(raw)
    readable = trace["state"] in ("review", "no_flags") and not raw.get("record_only")
    result = {"readable": readable, "roles": [], **{name: [] for name in _POLICIES}}
    if not readable:
        return result
    report = trajectory.parse_report(raw)
    roles = [r.get("role", "unknown") for r in report["root_causes"]]
    result["roles"] = roles
    result["secondary"] = [i for i, role in enumerate(roles, 1) if role == "secondary"]
    if roles == ["primary", "secondary"]:
        result["shape"] = [2]

    draft = wording.plan(
        raw, trace, wording.reported_series.inspect(raw, trace), wording.log_coverage.inspect(raw, trace), None
    )
    if not draft:
        return result
    trial = review_pairs._scope_view(raw, wording.preview(raw, draft))
    if trial is not None:
        original = review_pairs._view(report, explanations=True)
        _require(result["shape"] == [2])
        _require(trial["root_causes"] == original["root_causes"][:1])
        _require(len(trial["unexplained"]) == len(original["unexplained"]) + 1)
        _require(trial["unexplained"][:-1] == original["unexplained"])
        _require(
            {**trial, "root_causes": original["root_causes"], "unexplained": original["unexplained"]}
            == original
        )
        result["trial"] = [2]
    return result


def _compare(choices, linked):
    """Count only uniquely matched extra labels. Never infer a fresh pass from an edited report."""
    _require(set(choices) == set(linked))
    result = Counter()
    for name, selection in choices.items():
        row = linked[name]
        result["original_pass"] += row["original_pass"]
        result["readable"] += selection["readable"]
        result["readable_pass"] += row["original_pass"] and selection["readable"]
        result["secondary_in_readable_pass"] += bool(selection["secondary"]) and row["original_pass"]
        result["different_shape_and_trial"] += selection["shape"] != selection["trial"]
        result["original_extras"] += row["extras"]
    policies = {}
    for policy in _POLICIES:
        totals = Counter()
        for name, selection in choices.items():
            row = linked[name]
            picked = selection[policy]
            if not picked:
                continue
            _require(selection["readable"] and len(set(picked)) == len(picked))
            roots = row["roots"]
            _require([r["role"] for r in roots] == selection["roles"])
            _require(all(0 < i <= len(roots) and roots[i - 1]["role"] == "secondary" for i in picked))
            matched = sum(roots[i - 1]["same_service"] for i in picked)
            _require(matched <= row["extras"])
            totals["runs"] += 1
            totals["claims"] += len(picked)
            totals["selected_pass"] += row["original_pass"]
            totals["unique_extra_matches"] += matched
            totals["unmatched_claims"] += len(picked) - matched
            # Strict sensitivity: don't count an apparent rescue when a selected
            # claim lacks a matching extra, or when another extra would remain.
            if matched and matched == len(picked) == row["extras"] and not row["original_pass"]:
                low, high = row["without_extras"]
                totals["eligible_low"] += low
                totals["eligible_high"] += high
        policies[policy] = {
            k: totals[k]
            for k in (
                "runs",
                "claims",
                "selected_pass",
                "unique_extra_matches",
                "unmatched_claims",
                "eligible_low",
                "eligible_high",
            )
        }
    return {"runs": len(choices), **result, "policies": policies, "new_judgments": 0}


def collect():
    choices, frozen, hashes = {}, {}, {}
    for path in trajectory_cost.sources(trajectory_cost.DEFAULT):
        payload = holmes_io.read_payload(path)
        raw = holmes_io.parse_object(payload)
        _require(not raw.get("route_counts"))
        hashes[path.name] = sha256(payload).hexdigest()
        choices[path.stem] = select(raw)
        frozen[path.name] = claim_scope_audit.screen(raw), hashes[path.name]
    # Bind the exact bytes already used above. Consult labels only after
    # every decision is frozen, including the two naive comparators.
    grades, key = compare_grades.load(review_audit.GRADES / "grades_final.json", fingerprints=hashes)
    compare_grades.checked_batches(key, fingerprints=hashes)
    snapshot = review_queue_audit._snapshot(hashes, trajectory_cost.FILES)
    paired = claim_scope_audit.pair(frozen, grades, key, files=trajectory_cost.FILES)
    return {"version": 1, "snapshot": snapshot, **_compare(choices, paired["by_run"])}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        result = collect()
        write(args.out, result)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        parser.exit(2, "Could not verify scope sensitivity.\n")
    print(json.dumps(result["policies"]))


if __name__ == "__main__":
    main()
