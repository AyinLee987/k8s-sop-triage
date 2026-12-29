"""R247. When can a responder first review the age of a visible frontend failure?"""

from __future__ import annotations

from collections import Counter
from itertools import pairwise
from typing import NamedTuple

from scripts import history_holmes as source
from scripts import history_rollout as roll
from triage import (
    dispatch_review,
    tool_coach,
)
from triage import (
    holmes_io as io,
)
from triage import (
    monitor_log_scope as old,
)
from triage.log_time import NS, timestamp_ns

need = source.require
h = source.first.h
MARGIN = 60 * NS


class Row(NamedTuple):
    issued: int
    line: int
    end: int | None


class Frame(NamedTuple):
    visible: int
    excess: int
    rows: tuple[Row, ...]
    early: tuple[Row, ...]


def estimate(history):
    users = [m["content"] for m in history if m["role"] == "user"]
    need(len(users) == 1)
    stamps = source.CLOCK.findall(users[0])
    secs = source.DURATION.findall(users[0])
    need(len(stamps) == len(secs) == 1 and int(secs[0]) > 0)
    return (int(stamps[0]) - int(secs[0])) * NS


def completed(history):
    """Yield a copy at the last reply of each batch, before any following model text."""
    prefix = []
    pending = set()
    seen = set()
    for msg in history:
        prefix.append(msg)
        role = msg["role"]
        if role == "tool":
            cid = msg["tool_call_id"]
            need(cid in pending)
            pending.remove(cid)
            if not pending:
                yield list(prefix)
            continue
        need(not pending)
        if role == "assistant":
            ids = [c["id"] for c in msg.get("tool_calls") or []]
            pending = set(ids)
            need(ids and len(ids) == len(pending) and not seen.intersection(pending))
            seen.update(pending)
        else:
            need(not seen and role in ("system", "developer", "user"))
    need(seen and not pending)


def frame(batch, report, rows, start):
    need(len(rows) == report["visible_5xx"] and report["through_turn"] == batch)
    extra = max(0, len(rows) - report["monitor_5xx"])
    need(extra == report.get("unaccounted_min", 0))
    need(report["state"] == ("check_scope" if extra else "no_verified_excess"))
    return Frame(
        batch + 1,
        extra,
        tuple(rows),
        tuple(row for row in rows if row.end is not None and row.end < start - MARGIN),
    )


def observe(prefix):
    batch, _ = dispatch_review._inventory(prefix, complete=True)
    baseline = old.inspect(prefix)
    entries = tool_coach._arrivals(prefix, latest_only=False)
    rows = [
        Row(pos["issued"], obs.completion_line, timestamp_ns(record["timestamp"]))
        for pos, obs, record in old._distinct(entries)
        if 500 <= obs.status < 600
    ]
    return frame(batch, baseline, rows, estimate(prefix))


def collect(observer=observe):
    result = {}
    for batch, cases in source.BATCHES.items():
        for case in cases:
            for i in (1, 2, 3):
                key = f"{case}-r{i}"
                path = source.ROOT / batch / (key + ".json")
                record = io.read_response(path)
                need(not record.get("num_compactions") and io.problem(record) is None)
                messages = io.evidence_history(record)
                io.completed_tools(messages)
                need(
                    messages[-1]["role"] == "assistant"
                    and not messages[-1].get("tool_calls")
                )
                snapshots = [observer(prefix) for prefix in completed(messages[:-1])]
                need(key not in result and snapshots)
                result[key] = (path, snapshots)
    need(len(result) == 42)
    return result


def changes(timeline, field):
    active = [bool(getattr(s, field)) for s in timeline]
    first = next((s.visible for v, s in zip(active, timeline, strict=True) if v), None)
    return {
        "first": first,
        "remaining": None if first is None else timeline[-1].visible - first,
        "retired": sum(a and not b for a, b in pairwise(active)),
        "final": active[-1],
    }


def refs(s):
    return sorted((r.issued, r.line) for r in s.early)


def review(archive):
    """Open the stored monitor time and answer only after both notices are frozen."""
    counts = {p: Counter() for p in ("formal", "pilot")}
    trace = {}
    for key, (path, timeline) in archive.items():
        record = io.read_response(path)
        messages = io.evidence_history(record)
        events, prose, final = roll.visible(messages)
        need([s.visible for s in timeline] == list(range(2, final + 1)))
        since = timestamp_ns(record["before"]["since"])
        need(since is not None)
        group = "formal" if key.startswith(source.BATCHES["v4-learn-S0"]) else "pilot"
        extra = changes(timeline, "excess")
        early = changes(timeline, "early")
        mid = any(3 <= turn < final for turn in prose)
        slots = bool(source.inspect(record)["items"])
        marked = {r for s in timeline for r in s.early}
        visible = {r for s in timeline for r in s.rows}
        first = next((s for s in timeline if s.early), None)
        a_first = next((s for s in timeline if s.excess), None)
        stats = counts[group]
        stats.update(
            a_visible_first=len(a_first.rows) if a_first else 0,
            b_visible_first=len(first.early) if first else 0,
            different_batches=sum(bool(s.excess) != bool(s.early) for s in timeline),
        )
        stats.update(
            n=1,
            calls=len(events),
            batches=len(timeline),
            middle=int(mid),
            slots=int(slots),
            slots_middle=int(mid and slots),
            visible=len(visible),
            marked=len(marked),
            not_older=sum(r.end >= since for r in marked),
            unmarked_older=sum(
                r.end is not None and r.end < since for r in visible - marked
            ),
            both=int(bool(extra["first"] and early["first"])),
            b_first=int(
                bool(
                    early["first"]
                    and extra["first"]
                    and early["first"] < extra["first"]
                )
            ),
            a_first=int(
                bool(
                    early["first"]
                    and extra["first"]
                    and extra["first"] < early["first"]
                )
            ),
        )
        for name, notice in (("A", extra), ("B", early)):
            stats.update(
                {
                    name + "_ever": int(notice["first"] is not None),
                    name + "_before_last": int(bool(notice["remaining"])),
                    name + "_retired": notice["retired"],
                    name + "_remaining": notice["remaining"] or 0,
                }
            )
        trace[key] = {
            "A": extra,
            "B": early,
            "last": final,
            "middle": mid,
            "a_visible_first": len(a_first.rows) if a_first else 0,
            "first_refs": refs(first) if first else [],
            "last_refs": refs(timeline[-1]),
            "visible": len(visible),
            "marked": len(marked),
        }
    return {"counts": counts, "trace": trace}


if __name__ == "__main__":
    print(h.encode(review(collect())))
