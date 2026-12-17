"""Count prospective GetQuote follow-up targets at their first visible decision. No execution."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_coach_replay, trajectory_cost
from triage import (
    cart_request_review,
    cart_rpc_review,
    holmes_io,
    log_pages,
    quote_targets,
    trajectory,
    turn_replay,
    visible_failures,
)


def _require(valid):
    if not valid:
        raise ValueError("unverified quote target alignment")


def _freeze(messages):
    turns, pending = 0, []
    for i, message in enumerate(messages):
        if message["role"] != "assistant":
            continue
        turns += 1
        # Freeze coordinates only. Do not carry request IDs into the
        # retrospective alignment or the output.
        for group in quote_targets.fresh(messages[:i]):
            _require(group.decision == turns and group.targets)
            pending.append(
                (turns, group.issued, tuple((t.error_line, t.completion_line) for t in group.targets))
            )
    return turns, pending


def _corroborate(raw, trace):
    # Archived evidence is a retrospective check. A malformed diagnosis
    # may still allow source diagnostics, never a report edit.
    args, conflicts = {}, {}
    events = log_pages.reviewed_events(raw, trace, args, conflicts=conflicts, allow_abstain=True)
    pairs = set()
    for event, body, footer, _ in log_pages.validated_pages(raw, events or (), args, ("frontend",)):
        call = event["call"]
        if (
            call in conflicts
            or not visible_failures._single_origin(body, args[call])
            or not log_pages.archived_output(raw["tool_calls"][call - 1], body, footer, args[call])
        ):
            continue
        for obs in visible_failures.current_page(body, args[call]):
            if cart_rpc_review._group(obs) == ("caller", "shippingservice.GetQuote", "Unimplemented"):
                pairs.add((call, obs.error_line, obs.completion_line))
    return pairs


def review(raw):
    messages = holmes_io.evidence_history(raw)
    turns, frozen = _freeze(messages)
    requests = tool_coach_replay._requests(messages, raw["tool_calls"])
    trace = trajectory.review(raw)
    projection = turn_replay.project(raw, trace)
    verified = _corroborate(raw, trace) if frozen else set()
    _require(projection.get("available"))
    # Final prefix is used only to identify later vetoes. A later call
    # cannot increase or supply any earlier group.
    final = cart_request_review.review(messages)
    _require(final)
    surviving = {(r["issued"], r["error_line"], r["completion_line"]) for r in quote_targets._refs(final)}
    pages = []
    for decision, issued, coords in frozen:
        call, sent, name, _ = requests[issued - 1]
        event = projection["events"][call - 1]
        _require(name == event["tool"] == "fetch_pod_logs")
        _require(0 < issued <= len(requests) and event["call"] == call and event["turn"] == sent)
        _require(sent < event["visible_from"] == decision <= turns)
        _require(all(type(i) is int and type(j) is int and 0 < i < j for i, j in coords))
        _require(len(set(coords)) == len(coords))
        pages.append(
            {
                "decision": decision,
                "issued": issued,
                "call": call,
                "targets": len(coords),
                "retained": sum((issued, i, j) in surviving for i, j in coords),
                "corroborated": sum((call, i, j) in verified for i, j in coords),
            }
        )
    return {"turns": turns, "requests": len(requests), "pages": pages}


def audit():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    checks = [review(holmes_io.read_response(p)) for p in files]
    pages = [row for c in checks for row in c["pages"]]
    return {
        "version": 1,
        "summary": {
            "runs": len(checks),
            "turns": sum(c["turns"] for c in checks),
            "requests": sum(c["requests"] for c in checks),
            "with_targets": sum(bool(c["pages"]) for c in checks),
            "decisions": sum(len({p["decision"] for p in c["pages"]}) for c in checks),
            "pages": len(pages),
            "targets": sum(p["targets"] for p in pages),
            "retained": sum(p["retained"] for p in pages),
            "corroborated": sum(p["corroborated"] for p in pages),
            "single_target_pages": sum(p["targets"] == 1 for p in pages),
            "by_cap": [
                {"cap": cap, "covered": sum(min(p["targets"], cap) for p in pages)}
                for cap in (1, 2, 4, 8, 16, 32, 64)
            ],
        },
        "pages": pages,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = audit()
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    except (OSError, *cart_request_review._INVALID):
        parser.exit(2, "Could not verify quote lookup counts.\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
