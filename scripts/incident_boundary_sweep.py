"""R154. Exhaustively check eight synthetic rejections under FIFO completion.

This is a distribution over legal schedules, not an estimate of field prevalence.
Only public MCP boundaries are counted, without inferring what the agent read.
"""

import json
from collections import Counter
from math import comb
from time import perf_counter

from scripts import incident_boundaries, incident_events
from triage.incident_reader import receipt

N = 8
BODY = "Read unavailable"


def schedules(n=N):
    """Yield positive starts and negative finishes. Both sequences respect FIFO."""

    def visit(sent, done, prefix):
        if done == n:
            yield prefix
            return
        if sent < n:
            yield from visit(sent + 1, done, (*prefix, sent + 1))
        if done < sent:
            yield from visit(sent, done + 1, (*prefix, -(done + 1)))

    yield from visit(0, 0, ())


def _item(start, fields):
    return {"type": "item.started" if start else "item.completed", "item": fields}


def sample(schedule):
    wrapper = {
        "id": "synthetic-outer",
        "type": "tool_call",
        "tool": "exec",
        "namespace": "functions",
    }
    events = [_item(True, {**wrapper, "status": "in_progress"})]
    receipts = []
    for tick, k in enumerate(schedule, 1):
        i = abs(k)
        args = {"command": f"logs synthetic-{i}", "key": f"private-{i}"}
        call = {
            "type": "mcp_tool_call",
            "server": "oncall",
            "tool": "inspect",
            "id": f"session-item-{i}",
            "arguments": args,
        }
        if k > 0:
            events.append(_item(True, {**call, "status": "in_progress"}))
            receipts.append(receipt(receipts, "inspect", args, tick, False, BODY))
        else:
            result = {"content": [{"type": "text", "text": BODY}], "isError": True}
            events.append(
                _item(False, {**call, "status": "completed", "result": result})
            )
    events.extend(
        [_item(False, {**wrapper, "status": "completed"}), {"type": "turn.completed"}]
    )
    return b"\n".join(json.dumps(e).encode() for e in events), receipts


def truth(schedule):
    """At a start, each previously opened, unfinished request overlaps it once."""
    active = pairs = after = 0
    rejected = False
    for k in schedule:
        if k > 0:
            pairs += active
            after += int(rejected)
            active += 1
        else:
            rejected = True
            active -= 1
    return pairs, after


def _check(schedule, positions):
    expected = [
        {
            "issued": i,
            "batch": 1,
            "start": schedule.index(i) + 1,
            "end": schedule.index(-i) + 1,
            "extra": True,
            "ok": False,
        }
        for i in range(1, N + 1)
    ]
    # Exact JSON excludes unexpected fields, IDs, arguments and digests, and
    # distinguishes booleans from integers despite Python's equality semantics.
    encoded = json.dumps(positions, sort_keys=True)
    if encoded != json.dumps(expected, sort_keys=True):
        raise ValueError("missing, changed or unredacted boundaries")
    return encoded


def sweep():
    start = perf_counter()
    old, new = set(), set()
    overlaps, later = Counter(), Counter()
    checked = 0
    for schedule in schedules():
        raw, rows = sample(schedule)
        original = incident_events.compact(raw)
        if original["calls"] or original["issues"] != ["invalid_event"]:
            raise ValueError("unexpected baseline result")
        old.add(json.dumps(original, sort_keys=True))
        positions = incident_boundaries.project(raw, rows)
        new.add(_check(schedule, positions))
        pair_count, after = truth(schedule)
        if incident_boundaries.counts(positions) != (pair_count, after):
            raise ValueError("disagreement with raw event order")
        overlaps[pair_count] += 1
        later[after] += 1
        checked += 1
    if checked != comb(2 * N, N) // (N + 1) or len(new) != checked or len(old) != 1:
        raise ValueError("incomplete FIFO contrast")
    return {
        "verified": checked,
        "distinct_original": len(old),
        "distinct_anonymous": len(new),
        "overlap_pairs": dict(sorted(overlaps.items())),
        "starts_after_first_rejection": dict(sorted(later.items())),
        "seconds": round(perf_counter() - start, 4),
    }


if __name__ == "__main__":
    print(json.dumps(sweep()))
