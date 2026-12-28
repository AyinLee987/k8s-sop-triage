"""Upper bound on early, publicly stated attribution in 18 November CPU pilots."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

from triage import cfs_citations, holmes_io, trajectory

ROOT = Path(__file__).resolve().parents[1]
PILOTS = {
    "v4-pilot-cpu": ("FL01", "FV01"),
    "v4-pilot-cpu2": ("FL08", "FV02", "FV07", "FV08"),
}
# Hash relative path, NUL, and binary SHA-256 for each original c5b585ef blob.
MANIFEST = "312800be21d7931896845e7e791aee5bccd3e3a2e332d5f8db51a5eb832be0ba"


def verified():
    checksum = hashlib.sha256()
    batch = {}
    for tag, cases in PILOTS.items():
        for case in cases:
            for rep in (1, 2, 3):
                identity = f"{case}-r{rep}"
                source = Path("results", "holmes_batch", tag, identity + ".json")
                data = (ROOT / source).read_bytes()
                checksum.update(
                    source.as_posix().encode("ascii")
                    + b"\0"
                    + hashlib.sha256(data).digest()
                )
                batch[identity] = data
    if checksum.hexdigest() != MANIFEST or len(batch) != 18:
        raise ValueError("original CPU pilot manifest mismatch")
    for key, blob in batch.items():
        yield key, json.loads(blob)


def exposed(turns, available):
    """Return public assistant turn numbers. Neither a tool argument nor a hidden rationale counts."""
    if not turns or turns[-1].get("tool_calls"):
        raise ValueError("incomplete final decision")
    if not available or any(
        type(n) is not int or not 1 <= n <= len(turns) for n in available
    ):
        raise ValueError("invalid visibility")
    public = []
    for idx, message in enumerate(turns[:-1], 1):
        text = message.get("content")
        if text is not None and not isinstance(text, str):
            raise ValueError("unclassified public message format")
        if text and text.strip() and min(available) <= idx:
            public.append(idx)
    return public


def screen(raw):
    if holmes_io.tool_history_problem(raw):
        raise ValueError("bad archival history")
    history = holmes_io.evidence_history(raw)
    req, reply = holmes_io.completed_tools(history)
    turns = [m for m in history if m["role"] == "assistant"]
    issues = {}
    events = trajectory.observation_events(raw, conflicts=issues)
    trace = trajectory.review(raw)
    if (
        not holmes_io.replay_counts_match(raw, len(turns))
        or len(turns) != trace["turns"]
        or len(req) != len(events)
        or len(raw["tool_calls"]) != len(events)
        or set(reply) != {call["tool_call_id"] for call in raw["tool_calls"]}
    ):
        raise ValueError("incomplete ledger")
    pages = cfs_citations._pages(raw, trace)
    found = [e for e in events if e["tool"] == "boutique_pod_metrics"]
    if not pages or {row[2]["call"] for row in pages} != {e["call"] for e in found}:
        raise ValueError("unverified Pod metrics, cannot infer absence")
    available = []
    for event in found:
        if event["call"] in issues or event["status"] == "error":
            raise ValueError("unusable Pod table")
        available.append(event["visible_from"])
    candidates = exposed(turns, available)
    old = cfs_citations.inspect(raw, trace)
    return {
        "decision_turn": len(turns),
        "tool_requests": len(req),
        "other_conflicts": len(issues),
        "metric_calls": len(found),
        "first_visible": min(available),
        "public_after": len(candidates),
        "public_turns": " ".join(map(str, candidates)),
        "report_state": trace["state"],
        "matched_citations": len(old)
        if trace["state"] in ("review", "no_flags")
        else None,
        "old_exclusive": sum(bool(x["alternatives"]) for x in old)
        if trace["state"] in ("review", "no_flags")
        else None,
    }


def summarize(rows):
    candidates = [r for r in rows if r["public_after"] > 0]
    return {
        "investigations": len(rows),
        "public_runs": len(candidates),
        "upper_bound_cases": sorted({r["run"].split("-")[0] for r in candidates}),
        **{
            k: sum(r[k] for r in rows)
            for k in (
                "metric_calls",
                "public_after",
                "tool_requests",
                "other_conflicts",
            )
        },
        "old_eligible": sum(r["matched_citations"] is not None for r in rows),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", action="store_true")
    args = parser.parse_args()
    rows = [{"run": run, **screen(raw)} for run, raw in verified()]
    if args.csv:
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        print(json.dumps(summarize(rows)))


if __name__ == "__main__":
    main()
