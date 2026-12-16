"""How much evidence was returned together in a single visible EndpointSlice reply?"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import endpoint_evidence, endpoint_retry, holmes_io, service_targets


def _require(ok):
    if not ok:
        raise ValueError("incomplete evidence review")


def audit(raw):
    _require(not raw.get("record_only"))
    _, ledger = trajectory_cost.audit(raw)
    messages = holmes_io.evidence_history(raw)
    mode = raw.get("endpoint_feedback_mode")
    indices = {c["tool_call_id"]: n for n, c in enumerate(raw["tool_calls"], 1)}
    replay = endpoint_retry.scan(messages, indices, replay_mode=mode)
    observed = {r["call"]: r for r in replay["observations"]}
    requests, evidence = {}, []
    by_call = {row["call"]: row for row in ledger}
    for message in messages:
        if message["role"] == "assistant":
            for req in message.get("tool_calls") or []:
                call = indices[req["id"]]
                if call in observed:
                    requests[call] = endpoint_retry._request(req, call, by_call[call]["turn"])
            continue
        if message["role"] != "tool":
            continue
        call = indices[message["tool_call_id"]]
        if call not in requests:
            continue
        request = requests.pop(call)
        original = observed[call]
        _require(request and original["visible_from"] == request.turn + 1)
        item = {"call": call, "visible_from": original["visible_from"], "category": original["category"]}
        if original["category"] == "nonempty":
            data, result = endpoint_retry._reply(request, message, replay_mode=mode)
            _require(result == "nonempty")
            facts = endpoint_evidence.summarize(request.params, data)
            if facts is not None:
                _require(facts["joint_ready"] <= facts["joint_rows"] <= facts["addressed_members"])
                _require(facts["joint_ready"] <= facts["ready_addressed"] <= facts["ready_true"])
                _require(facts["ready_true"] + facts["ready_false"] <= facts["member_rows"])
                item["counts"] = facts
        evidence.append(item)
    _require(not requests and len(observed) == len(evidence) == len(replay["decisions"]))
    return sorted(evidence, key=lambda e: (e["visible_from"], e["call"]))


def summarize(runs):
    counts = Counter()
    replies, rows = Counter(), Counter()
    for entries in runs.values():
        for item in entries:
            counts["slice_requests"] += 1
            if item["category"] != "nonempty":
                continue
            counts["nonempty"] += 1
            if "counts" not in item:
                counts["not_assessed"] += 1
                continue
            counts["assessed"] += 1
            numbers = item["counts"]
            rows.update(numbers)
            replies.update({key: int(value > 0) for key, value in numbers.items()})
    return {
        "counts": dict(sorted(counts.items())),
        "replies_with_evidence": dict(replies),
        "row_totals": dict(rows),
    }


def _targets(reviews):
    rows = [row for view in reviews.values() for row in view["rows"]]
    groups = [item for row in rows for item in row["items"]]
    checked = [g for g in groups if g["counts"] is not None]
    matched = [g for g in checked if g["counts"]["target_ready"]]
    return {
        "summary": {
            "investigations": dict(sorted(Counter(v["state"] for v in reviews.values()).items())),
            "linked_nonempty": len(rows),
            "pages": dict(sorted(Counter(row["state"] for row in rows).items())),
            "service_groups": len(groups),
            "mappings": dict(sorted(Counter(g["mapping"] for g in groups).items())),
            "members": {
                key: sum(g["counts"][key] for g in checked)
                for key in ("ready_addressed", "target_ready", "target_other", "target_unresolved")
            },
            "pages_with_target": sum(
                any(g["counts"] and g["counts"]["target_ready"] for g in row["items"]) for row in rows
            ),
            "groups_with_target": len(matched),
            "groups_with_target_and_different_selector": sum(g["selector"] == "different" for g in matched),
        },
        "runs": reviews,
    }


def reproduce(*, with_targets=False):
    runs, reviews = {}, {}
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if with_targets:
        _require(tuple(path.name for path in files) == trajectory_cost.FILES)
    for path in files:
        raw = holmes_io.read_response(path)
        if entries := audit(raw):
            runs[path.stem] = entries
        if with_targets:
            reviews[path.stem] = service_targets.inspect(raw)
    result = {"version": 1, "runs_checked": len(files), **summarize(runs), "runs": runs}
    if with_targets:
        result["service_targets"] = _targets(reviews)
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--service-targets", action="store_true", help="check target ports by Service name")
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("use a new filename")
        report = reproduce(with_targets=args.service_targets)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(encoded)
    except (OSError, TypeError, ValueError, KeyError, IndexError, RecursionError, AttributeError):
        cli.exit(2, "Cannot verify the complete cohort or write the report.\n")
    console = {k: v for k, v in report.items() if k not in ("runs", "service_targets")}
    if args.service_targets:
        console["service_targets"] = report["service_targets"]["summary"]
    print(json.dumps(console))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
