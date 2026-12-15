"""Replay submitted cart investigations, branching at the last decision only.

The evaluator may replay the original queries against the immutable adapter to
check their integrity. The reviewer receives only the ticket and visible replies.
Private answer keys are used exclusively by the separate comparison command.
"""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path

from triage.cart_review import audit

from . import challenge


def _write(path, data):
    with path.open("xb") as stream:
        stream.write(challenge._encode(data))


def branch(task, rows, execute, extra_queries=0):
    """Validate the original prefix before allowing any extra observation."""
    if type(extra_queries) is not int or not 0 <= extra_queries <= challenge.LIMIT:
        raise ValueError("invalid supplemental query budget")
    if not rows or len(rows) > challenge.LIMIT + 1:
        raise ValueError("expected a bounded investigation")
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"request", "reply"}:
            raise ValueError("broken investigation")
        request = row["request"]
        submitted = isinstance(request, dict) and request.get("op") == "submit"
        if submitted != (i == len(rows) - 1):
            raise ValueError("expected one final submission")
        expected = {"received": True} if submitted else execute(request)
        if challenge._encode(expected) != challenge._encode(row["reply"]):
            raise ValueError("stale or tampered evidence")

    original = rows[-1]["request"]
    history = rows[:-1]
    extra = []
    while True:
        result = audit(task, history + extra, original)
        if (
            result["state"] != "evidence_required"
            or len(extra) >= extra_queries
            or len(history) + len(extra) >= challenge.LIMIT
        ):
            break
        query = result["query"]
        if any(q["request"] == query for q in history + extra):
            break
        extra.append({"request": query, "reply": execute(query)})

    # Preserve the original for an inconclusive branch; do not silently improve a
    # score by padding its evidence with post-hoc queries.
    applied = result["state"] == "proposed"
    output = (
        history + extra + [{"request": result["proposal"], "reply": {"received": True}}] if applied else rows
    )
    report = {
        "submission_step": len(rows),
        "additional_calls": extra,
        "decision": result,
        "changed": applied,
        "original": original,
    }
    return output, report


def fingerprint(attempts):
    snapshot = {}
    for path in attempts.iterdir():
        if (
            path.suffix != ".jsonl"
            or not challenge.ID.fullmatch(path.stem)
            or path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 512_000
        ):
            raise ValueError("unexpected attempt file")
        snapshot[path.name] = sha256(path.read_bytes()).hexdigest()
    return snapshot


def repair(batch, attempts, out, extra_queries=0):
    """This phase has no reference to answers.json. Never fill missing or malformed submissions."""
    snapshot = fingerprint(attempts)
    if not snapshot or not 0 <= extra_queries <= challenge.LIMIT:
        raise ValueError("expected at least one attempt and a valid query budget")
    output, reports = out / "attempts", out / "reviews"
    out.mkdir(parents=True, exist_ok=False)
    output.mkdir()
    reports.mkdir()
    total = {"attempts": 0, "changed": 0, "invalid": 0, "additional_queries": 0, "needs_evidence": 0}
    for name in snapshot:
        path = attempts / name
        task, store = challenge._load_scene(batch, path.stem)
        total["attempts"] += 1
        try:
            rows = [json.loads(line) for line in path.read_bytes().splitlines()]
            revised, report = branch(
                task,
                rows,
                lambda req, snapshot_store=store: challenge.query(snapshot_store, req),
                extra_queries,
            )
        except (RecursionError, ValueError):
            total["invalid"] += 1
            _write(reports / (path.stem + ".json"), {"state": "invalid_trace"})
            continue
        total["changed"] += report["changed"]
        total["additional_queries"] += len(report["additional_calls"])
        total["needs_evidence"] += report["decision"]["state"] == "evidence_required"
        _write(reports / (path.stem + ".json"), report)
        with (output / path.name).open("xb") as stream:
            for row in revised:
                stream.write(challenge._encode(row))
    if snapshot != fingerprint(attempts):
        raise ValueError("original attempts changed during replay")
    _write(
        out / "receipt.json", {"before": snapshot, "after": fingerprint(output), "extra_queries": extra_queries}
    )
    _write(out / "summary.json", total)
    return total


def compare(batch, attempts, branch_dir, *, scorer=challenge.score):
    receipt = json.loads((branch_dir / "receipt.json").read_bytes())
    if receipt["before"] != fingerprint(attempts) or receipt["after"] != fingerprint(branch_dir / "attempts"):
        raise ValueError("stale comparison")
    before = scorer(batch, attempts)
    after = scorer(batch, branch_dir / "attempts")
    outcomes = {"kept_correct": 0, "kept_incorrect": 0, "corrected": 0, "regressed": 0}
    for name, old in before["results"].items():
        new = after["results"][name]
        outcome = (
            ("kept_correct" if new["joint"] else "regressed")
            if old["joint"]
            else ("corrected" if new["joint"] else "kept_incorrect")
        )
        outcomes[outcome] += 1
    return {
        "total": before["total"],
        **outcomes,
        **{k: [before[k], after[k]] for k in ("joint", "overclaim", "false_alarm", "missing")},
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=("review", "compare"))
    cli.add_argument("batch", type=Path)
    cli.add_argument("attempts", type=Path)
    cli.add_argument("branch", type=Path)
    cli.add_argument("--extra-queries", type=int, choices=range(challenge.LIMIT + 1), default=0)
    args = cli.parse_args()
    if args.mode == "review":
        summary = repair(args.batch, args.attempts, args.branch, args.extra_queries)
    else:
        summary = compare(args.batch, args.attempts, args.branch)
        _write(args.branch / "comparison.json", summary)
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
