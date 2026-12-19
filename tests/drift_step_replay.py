"""Exercise the stateless phase reader against each learning draft and each completed batch."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from drift_batch_replay import _times, worker

from scripts import redecision
from triage import decision_drift, drift_prompt, holmes_io
from triage.redecision import require


def _snapshots(h):
    for i, m in enumerate(h):
        if m["role"] != "assistant":
            continue
        tools = m.get("tool_calls") or []
        yield h[: i + 1], "tools" if tools else "answer"
        if tools:
            end = i + 1 + len(tools)
            require(end < len(h) and h[end]["role"] == "assistant")
            yield h[:end], "replies"


def _project(row):
    return row["issued"], row["kind"], row["verified_by"]


def audit(h, call):
    full = decision_drift.locate(h, compacted=False)
    require(full and full["last"] == "answer")
    expected = decision_drift.verified_actions(full)
    observed = {}
    totals = Counter(runs=1)
    turn = 0
    draft = None
    for prefix, phase in _snapshots(h):
        if phase != "replies":
            turn += 1
        response = call(prefix, phase)
        require(response["state"] == "ready" and response["phase"] == phase)
        require(type(response["turn"]) is int and response["turn"] == turn)
        items = response["phase_actions"]
        refs = [
            v for v in expected if v["turn"] == turn and (v["verified_by"] == "reply") == (phase == "replies")
        ]
        require([_project(v) for v in items] == [_project(v) for v in refs])
        totals[phase] += 1
        totals[phase + "_actions"] += len(items)
        totals[phase + "_positive"] += int(bool(items))
        for row, ref in zip(items, refs, strict=True):
            key = (turn, row["issued"])
            require(key not in observed)
            observed[key] = _project(row)
            if phase == "answer":
                require(ref["kind"] == "median_conflict")
                for k in ("field", "basis", "count", "rank", "reported_ms", "median_ms"):
                    require(holmes_io._same_json(row[k], ref[k]))
            else:
                require(holmes_io._same_json(row, drift_prompt._tool_note(ref)))
        if phase == "tools":
            draft = items
            require(response["requests"] == len(prefix[-1]["tool_calls"]))
        elif phase == "replies":
            batch = drift_prompt.verified_batch(prefix, compacted=False)
            require(response["draft_action_count"] == len(draft) and response["replies"] == batch["replies"])
            merged = sorted(draft + items, key=lambda row: row["issued"])
            require(holmes_io._same_json(merged, batch["actions"]))
            totals.update(
                tool_calls=batch["replies"],
                mixed=int(bool(draft and items)),
                draft_only=int(bool(draft and not items)),
                reply_only=int(bool(items and not draft)),
            )
            draft = None
    require(observed == {(v["turn"], v["issued"]): _project(v) for v in expected})
    require(len(observed) == len(expected) and turn == full["turns"])
    return totals


def run():
    totals = Counter()
    timings = {key: [] for key in ("tools", "replies", "answer")}
    seq = 0
    with worker("step") as read:

        def call(prefix, phase):
            nonlocal seq
            envelope = {"messages": prefix, "phase": phase, "compacted": False}
            wire = (
                json.dumps(envelope, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
                + b"\n"
            )
            seq += 1
            result, ns = read(wire, seq)
            timings[phase].append(ns)
            return result

        for _, h, _ in redecision.histories():
            totals.update(audit(h, call))
    require(totals["runs"] == totals["answer"] == 24)
    require(totals["tools"] == totals["replies"] == 451 and totals["tool_calls"] == 898)
    return {"counts": totals, "lines": seq, "timings": {k: _times(v) for k, v in timings.items()}}


def compare_links():
    """Two independent processes see the same prefixes. Alternate which one reads first."""
    from scripts import drift_proposal_scope

    times = {k: [] for k in ("plain", "links", "paired_difference")}
    counts = Counter()
    seq = 0
    with worker("step") as plain, worker("links") as linked:
        for _, history, _ in redecision.histories():
            expected = {}
            for source in drift_proposal_scope.inspect(history):
                origin = {k: source[k] for k in ("turn", "issued", "kind", "target")}
                for peer in source["peers"]:
                    expected.setdefault(peer["turn"], []).append({"source": origin, "current": peer})

            for prefix, phase in _snapshots(history):
                wire = (
                    json.dumps(
                        {"messages": prefix, "phase": phase, "compacted": False},
                        ensure_ascii=False,
                        allow_nan=False,
                        separators=(",", ":"),
                    ).encode()
                    + b"\n"
                )
                seq += 1
                # Alternating by line would put almost every tool draft first in one process.
                if counts["tools"] % 2:
                    result, ns = linked(wire, seq)
                    current, base_ns = plain(wire, seq)
                else:
                    current, base_ns = plain(wire, seq)
                    result, ns = linked(wire, seq)
                require(current["state"] == "ready" and current["phase"] == phase)
                counts[phase] += 1
                if phase == "tools":
                    times["plain"].append(base_ns)
                    times["links"].append(ns)
                    times["paired_difference"].append(ns - base_ns)
                    links = result.pop("links")
                    checks = []
                    for link in links:
                        require(set(link) == {"source", "current", "note"} and link["note"])
                        checks.append({k: link[k] for k in ("source", "current")})
                        counts["missing_revision"] += int(
                            link["current"].get("revision_request", {}).get("target") == "not_projected"
                        )
                    require(holmes_io._same_json(checks, expected.pop(current["turn"], [])))
                    counts["links"] += len(links)
                    counts["positive"] += bool(links)
                require(holmes_io._same_json(current, result))
            require(not expected)
    require(counts == Counter(tools=451, replies=451, answer=24, links=13, positive=11, missing_revision=4))
    return {"counts": counts, "lines": seq, "timings": {k: _times(values) for k, values in times.items()}}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--compare-links", action="store_true")
    compare = cli.parse_args().compare_links
    try:
        print(json.dumps(compare_links() if compare else run(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - do not expose any investigation
        sys.exit("Unable to verify the three decision phases.")
