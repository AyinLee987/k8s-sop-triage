"""Counterfactual replay on the frozen v2 store. No new LLM or cluster operations."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from triage.timeline_review import InsufficientEvidence, conclude, locate, next_query

from . import challenge, timeline
from .repair import _write, fingerprint


def _same(a, b):
    return challenge._encode(a) == challenge._encode(b)


def replay(task, rows, query, allow_branch=False):
    """First check recorder integrity. Separately account for intervention reads and integrity checks."""
    if (
        task.get("version") != timeline.VERSION
        or task.get("query_limit") != timeline.LIMIT
        or not 1 <= len(rows) <= timeline.LIMIT + 1
    ):
        raise ValueError("invalid timeline")
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"request", "reply"}:
            raise ValueError("invalid row")
        req = row["request"]
        final = isinstance(req, dict) and req.get("op") == "submit"
        if final != (i == len(rows) - 1) or not _same(
            row["reply"], {"received": True} if final else query(req)
        ):
            raise ValueError("missing decision or stale response")
    finding = locate(task, rows)
    cut = finding["step"] - 1 if finding["step"] is not None else len(rows) - 1
    result = {**finding, "retained_queries": cut, "branch_queries": 0, "changed": False}
    if finding["issue"] in (
        "unresolved_prerequisite",
        "unavailable_result",
        "legacy_evidence",
        "insufficient_evidence",
    ):
        return rows, {**result, "state": "abstain"}
    if cut < len(rows) - 1 and not allow_branch:
        return rows, {**result, "state": "needs_replay"}
    # No peeking at any response in the discarded suffix. Even calls that happen
    # to be identical are charged to the branch if re-issued after the cut.
    prefix = rows[:cut]
    while len(prefix) < timeline.LIMIT:
        request = next_query(task, prefix)
        if request is None:
            break
        if not allow_branch:
            return rows, {**result, "state": "needs_replay"}
        result["branch_queries"] += 1
        prefix.append({"request": request, "reply": query(request)})
    if next_query(task, prefix) is not None:
        return rows, {**result, "state": "abstain"}
    try:
        corrected = conclude(task, prefix)
    except InsufficientEvidence:
        return rows, {**result, "issue": "insufficient_evidence", "state": "abstain"}
    original = rows[-1]["request"]
    equal = (
        set(corrected) == set(original)
        and all(corrected[k] == original[k] for k in corrected if k != "events")
        and isinstance(original.get("events"), list)
        and all(isinstance(v, str) for v in original["events"])
        and (sorted(original["events"]) == corrected["events"])
    )
    if equal and cut == len(rows) - 1:
        return rows, {**result, "state": "keep", "issue": None, "step": None}
    changed = sorted(k for k in corrected if corrected[k] != original.get(k))
    output = prefix + [{"request": corrected, "reply": {"received": True}}]
    return output, {
        **result,
        "state": "branch" if result["branch_queries"] else "resubmit",
        "changed": True,
        "changed_fields": changed,
        "intervention": output[cut]["request"],
    }


def run(batch, original, branch, allow_branch=False):
    snapshot = fingerprint(original)
    if not snapshot:
        raise ValueError("missing input attempts")
    branch.mkdir(parents=True, exist_ok=False)
    runs, reports = branch / "attempts", branch / "reviews"
    runs.mkdir()
    reports.mkdir()
    states, calls, issues = Counter(), 0, Counter()
    for name in snapshot:
        ticket = Path(name).stem
        task, store = challenge._load_scene(batch, ticket)
        try:
            rows = [json.loads(s) for s in (original / name).read_bytes().splitlines()]
            output, report = replay(task, rows, lambda cmd, src=store: timeline.query(src, cmd), allow_branch)
        except (ValueError, RecursionError):
            states["invalid"] += 1
            _write(reports / f"{ticket}.json", {"state": "invalid"})
            continue
        states[report["state"]] += 1
        if report["issue"]:
            issues[report["issue"]] += 1
        calls += report["branch_queries"]
        _write(reports / f"{ticket}.json", report)
        with (runs / name).open("xb") as stream:
            for item in output:
                stream.write(challenge._encode(item))
    if snapshot != fingerprint(original):
        raise ValueError("input changed")
    _write(
        branch / "receipt.json", {"before": snapshot, "after": fingerprint(runs), "allow_branch": allow_branch}
    )
    totals = {"states": dict(states), "issues": dict(issues), "branch_queries": calls}
    _write(branch / "summary.json", totals)
    return totals


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("review", "compare"))
    cli.add_argument("batch", type=Path)
    cli.add_argument("attempts", type=Path)
    cli.add_argument("branch", type=Path)
    cli.add_argument("--allow-branch", action="store_true", help="replace queries from the implicated step")
    args = cli.parse_args()
    if args.mode == "compare":
        from .repair import compare

        result = compare(args.batch, args.attempts, args.branch, scorer=timeline.score)
        _write(args.branch / "comparison.json", result)
    else:
        result = run(args.batch, args.attempts, args.branch, args.allow_branch)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
