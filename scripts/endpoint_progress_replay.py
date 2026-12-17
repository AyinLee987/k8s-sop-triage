"""Measure when each requested field becomes visible in fixed learning histories."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import tool_coach_replay, trajectory_cost
from triage import endpoint_groups, endpoint_progress, holmes_io


def _require(ok):
    if not ok:
        raise ValueError("unverified endpoint prefix comparison")


def _freeze(messages):
    turns, frames = 0, []
    for i, m in enumerate(messages):
        if m["role"] == "assistant":
            turns += 1
            # At this point the upcoming action, later outcomes and archive
            # numbers are not available to the function under comparison.
            groups = endpoint_progress.at_decision(messages[:i])
            if groups:
                frames.append((turns, groups))
    return turns, frames


def _source(item, number, group):
    return (number, item["turn"], item["visible_from"], tuple(group["targets"]))


def _edge(error, page, number, relation):
    return (
        error,
        number,
        page["turn"],
        page["visible_from"],
        tuple(page["fields"]),
        tuple(page["missing"]),
        page["ready_label"],
        relation,
    )


def _expect(view):
    sources, edges = set(), set()
    for group in view["groups"]:
        for e in group["errors"]:
            sources.add(_source(e, e["call"], group))
        for p in group["pages"]:
            for link in p["timing"]:
                edges.add(_edge(link["error"], p, p["call"], link["relation"]))
    return sources, edges


def review(raw):
    messages = holmes_io.evidence_history(raw)
    turns, frames = _freeze(messages)
    issued = tool_coach_replay._requests(messages, raw["tool_calls"])
    view = endpoint_groups.inspect(raw, detailed=True)
    counts = Counter(
        runs=1,
        decisions=turns,
        touched=len(frames),
        updates=0,
        errors=0,
        pages=0,
        references=0,
        partial=0,
        single_page=0,
        none=0,
        final_decisions=0,
        final_none=0,
        final_partial=0,
        final_single_page=0,
        ready=int(view["state"] == "ready"),
    )
    sources, edges, receipts = set(), set(), set()

    def number(item):
        index = item["issued"]
        _require(type(index) is int and 0 < index <= len(issued))
        call, sent, tool, _ = issued[index - 1]
        _require(tool == "kubernetes_jq_query" and sent == item["turn"])
        return call

    for decision, groups in frames:
        counts["final_decisions"] += int(decision == turns)
        for group in groups:
            counts["updates"] += 1
            _require(group["coverage"] in ("partial", "single_page", "none"))
            counts[group["coverage"]] += 1
            if decision == turns:
                counts["final_" + group["coverage"]] += 1
            for key, new in (("errors", "new_errors"), ("pages", "new_pages")):
                _require(all(r["turn"] < r["visible_from"] <= decision for r in group[key]))
                _require(group[new] == [r["issued"] for r in group[key] if r["visible_from"] == decision])
            _require(group["new_errors"] or group["new_pages"])
            complete = [p for p in group["pages"] if not p["missing"]]
            expected = "single_page" if complete else "partial" if group["pages"] else "none"
            _require(group["coverage"] == expected)
            earliest = min((p["visible_from"] for p in complete), default=None)
            _require(group["first_full"] == [p["issued"] for p in complete if p["visible_from"] == earliest])
            by_id = {e["issued"]: e for e in group["errors"]}
            for e in by_id.values():
                key = _source(e, number(e), group)
                _require((key not in sources) == (e["visible_from"] == decision))
                sources.add(key)
            for p in group["pages"]:
                receipts.add(number(p))
                _require({t["error"] for t in p["timing"]} == by_id.keys())
                for link in p["timing"]:
                    e = by_id[link["error"]]
                    edge = _edge(number(e), p, number(p), link["relation"])
                    _require((edge not in edges) == (max(e["visible_from"], p["visible_from"]) == decision))
                    edges.add(edge)

    _require((sources, edges) == _expect(view))
    counts.update(errors=len(sources), pages=len(receipts), references=len(edges))
    return counts


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    total = Counter()
    for path in paths:
        total.update(review(holmes_io.read_response(path)))
    return dict(total)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = audit()
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, allow_nan=False, indent=2, sort_keys=True) + "\n")
    except (OSError, *endpoint_groups._INVALID):
        parser.exit(2, "Unable to verify visible EndpointSlice changes.\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
