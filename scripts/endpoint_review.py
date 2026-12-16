"""Reproduce private EndpointSlice audit counts for the original FL cohort. No jq or cluster needed."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import endpoint_query, endpoint_repair, holmes_io, trajectory


def summarize(rows):
    issues = [row for row in rows if row["review"] == "check"]
    missing = [row for row in issues if row["issue"] == "port_missing"]
    return {
        "queries": len(rows),
        "runs": len({r["run"] for r in rows}),
        "by_reply": dict(sorted(Counter(r["category"] for r in rows).items())),
        "by_review": dict(sorted(Counter(r["review"] for r in rows).items())),
        "flagged_runs": len({r["run"] for r in issues}),
        "by_issue": dict(sorted(Counter(r["issue"] for r in issues).items())),
        "nested_port_fields": {
            "null": sum(r["endpoint_rows"] for r in missing if r["access"] == "plain"),
            "empty_array": sum(r["endpoint_rows"] for r in missing if r["access"] == "optional"),
        },
        "queries_with_ports_in_same_reply": sum(bool(r["slices_with_ports"]) for r in missing),
        "slices_with_ports_in_same_reply": sum(r["slices_with_ports"] for r in missing),
        "index_errors_also_reading_nested_ports": sum(r.get("also_reads_nested_ports", False) for r in issues),
        "later_address_only_edits": sum("later" in r for r in issues),
    }


def _edits(raw, trace, observed):
    expected = {r["call"]: r for r in observed if r["review"] == "check"}
    rows = {p.summary["call"]: p for p in endpoint_repair.proposals(raw, trace)}
    if expected.keys() != rows.keys():
        raise ValueError("incomplete proposal coverage")
    result = []
    for call, proposal in rows.items():
        summary = proposal.summary.copy()
        original = expected[call]
        if any(original[k] != summary[k] for k in ("issue", "turn", "visible_from")):
            raise ValueError("mismatched proposal")
        # Only after committing an edit, compare to a later observed three-character deletion.
        if proposal.params and (later := original.get("later")):
            archived = raw["tool_calls"][later["call"] - 1]["result"]["params"]
            if proposal.params["jq_expr"] == archived["jq_expr"]:
                summary["later_match"] = later["call"]
        result.append(summary)
    return result


def _actions(rows):
    return {
        "actions": dict(sorted(Counter(r["action"] for r in rows).items())),
        "runs": len({r["run"] for r in rows}),
        "edits": dict(sorted(Counter(k for r in rows for k in r.get("edits", [])).items())),
        "drafts_needing_ready_review": sum(r["action"] == "draft" and r["review_ready"] for r in rows),
        "reconstructed_endpoint_rows": sum(r.get("endpoint_rows", 0) for r in rows),
        "exact_later_matches": sum("later_match" in r for r in rows),
    }


def reproduce(*, repairs=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete learning cohort")
    rows = []
    for path in paths:
        raw = holmes_io.read_response(path)
        trace = trajectory.review(raw)
        observed = endpoint_query.assess(raw, trace)
        entries = _edits(raw, trace, observed) if repairs else observed
        rows.extend({"run": path.stem, **r} for r in entries)
    if repairs:
        return {
            "version": 1,
            "runs": len(paths),
            "note": "候选修改仅在内存中生成。未执行历史请求或改稿。后续匹配只用于事后核对，重建结果不作为原始证据。",
            "summary": _actions(rows),
            "proposals": rows,
        }
    return {
        "version": 1,
        "runs": len(paths),
        "note": "只计已配对并可核对的 discovery.k8s.io/v1 EndpointSlice jq 查询。端点记录可重复。未判断的表达式不计作正确。未执行历史查询。",
        "summary": summarize(rows),
        "calls": rows,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--repairs", action="store_true", help="export proposed action types without query text"
    )
    args = parser.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            parser.error("use a new filename")
        result = reproduce(repairs=True) if args.repairs else reproduce()
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except (ValueError, TypeError, KeyError, RecursionError, OSError):
        parser.exit(2, "Cannot verify local FL inputs or write a new EndpointSlice review.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
