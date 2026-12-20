"""Compare line-count cautions to fixed synthetic exports and all learning batches."""

from __future__ import annotations

import argparse
import json
import os
import re
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as playback
from scripts import incident_stream_replay as stream
from scripts import log_budget_handoff as lab
from scripts import tool_coach_replay
from triage import (
    decision_log_limits,
    holmes_io,
    log_handoff,
    log_retry_bounds,
    log_time,
)
from triage.redecision import require

_TOOL = "fetch_pod_logs"
_CAPS = {None: list(range(1, 11)), 85: [4, 9], 91: [9], 100: [5, 8, 9], 101: [1, 5, 8]}


def _batch(api, other):
    calls, replies, bounds = [], {}, {}
    for n, (key, three) in enumerate(lab._ORDER, 1):
        snap = lab._make(key, "edge" if other and key == "f3n" else "base")
        item = json.loads(lab._read(api, key, snap, three)[0])
        args = item["params"]
        cid = f"example-{n}"
        calls.append(
            {"id": cid, "type": "function", "function": {"name": _TOOL, "arguments": json.dumps(args)}}
        )
        body = f"Params used for the tool call: {json.dumps(args)}. The tool call output follows on the next line.\n"
        meta = json.dumps({"tool_name": _TOOL, "tool_call_id": cid})
        replies[n] = {
            "role": "tool",
            "name": _TOOL,
            "tool_call_id": cid,
            "content": body + "tool_call_metadata=" + meta + "\n" + item["data"],
        }
        rows = [r for r in snap.requests if not three or 100 <= r.ms <= 999]
        size = sum(0 <= r.at <= 720000 for r in rows)
        bounds[n] = (len(rows), size)
        if not other:
            # lab._read also checks the exact lines, order and display footer.
            for limit in (size - 1, size, size + 1):
                require(lab._read(api, key, snap, three, limit)[2] == min(size, limit))
    return [{"role": "assistant", "tool_calls": calls}, *(replies[n] for n in lab._ARRIVAL)], bounds


def synthetic(api):
    results = []
    for other in (False, True):
        h, bounds = _batch(api, other)
        records = []
        for budget, expected in _CAPS.items():
            record = decision_log_limits.review(h, budget=budget)
            require([r["issued"] for r in record["pages"]] == expected)
            for row in record["pages"]:
                matched, size = bounds[row["issued"]]
                require(
                    (row["matched"], row["available"], row["shown"], row["omitted"])
                    == (matched, size, 1, size - 1)
                )
            records.append(record)
        results.append(records)
    require(holmes_io._same_json(*results))
    return {"tickets": 2, "queries_each": 10, "boundary_queries": 30, "at_100": _CAPS[100]}


def _independent(data, page, *, displayed=False):
    # A separate reading of the raw archive. Do not use formatter helpers or
    # infer the number of selected lines from the requested limit.
    body, mark, tail = data.replace("\r\n", "\n").rpartition("=" * 80 + "\nLOG QUERY METADATA\n")
    require(mark and len(body.strip().splitlines()) == page["shown"])
    [hits] = re.findall(r"(?m)^ +→ Matched: ([0-9,]+) logs ", tail)
    if displayed:
        [count] = re.findall(r"(?m)^Display: Showing all ([0-9,]+) filtered logs$", tail)
        require(int(count.replace(",", "")) == page["shown"] == page["available"] > 0)
        require(int(hits.replace(",", "")) == page["matched"] and page["omitted"] == 0)
        return
    [sizes] = re.findall(
        r"(?m)^Display: Showing latest ([0-9,]+) of ([0-9,]+) filtered logs \(([0-9,]+) omitted\)$", tail
    )
    shown, available, omitted = (int(s.replace(",", "")) for s in sizes)
    require(shown + omitted == available)
    require(
        (shown, available, omitted, int(hits.replace(",", "")))
        == tuple(page[k] for k in ("shown", "available", "omitted", "matched"))
    )


def _closed(data, args):
    _, mark, tail = data.replace("\r\n", "\n").rpartition("=" * 80 + "\nLOG QUERY METADATA\n")
    stamps = re.findall(r"(?m)^- Query executed at: (\S+) \(UTC\)$", tail)
    if not mark or len(stamps) != 1:
        return False
    at = log_time.timestamp_ns(stamps[0])
    start, end = (log_time.timestamp_ns(args.get(k)) for k in ("start_time", "end_time"))
    return None not in (start, end, at) and start < end <= at


def _expected(h, archive, *, displayed=False):
    state = "displayed" if displayed else "omitted"
    raw = {"messages": h, "tool_calls": archive, "result": h[-1]["content"]}
    report = log_handoff.inspect(raw)
    rows = {r["call"]: r for r in report["rows"]} if report else {}
    expected = []
    for issued, (slot, turn, name, args) in enumerate(tool_coach_replay._requests(h, archive), 1):
        row = rows.get(slot)
        if name != _TOOL or not row or row["state"] != state or row["multiple_containers"]:
            continue
        if not args or not (args.get("filter") or "").strip() or args.get("exclude_filter") is not None:
            continue
        if displayed and not log_retry_bounds._literals(args["filter"]):
            continue
        data = archive[slot - 1]["result"]["data"]
        if not _closed(data, args):
            continue
        matched = row["total"] - row["losses"]["include"]
        if matched <= row["available"]:
            continue
        page = {
            "turn": turn,
            "issued": issued,
            "matched": matched,
            **{k: row[k] for k in ("shown", "available", "omitted", "visible_from")},
        }
        _independent(data, page, displayed=displayed)
        expected.append(page)
    return expected


class _Reader(playback._Replay):
    def __init__(self, h, archive):
        super().__init__(h, archive)
        self.pages = []
        self.samples = Counter()

    def _complete(self, *, messages, stream, **kwargs):
        if self.calls:
            self.samples["batches_checked"] += 1
            for budget in (None, 100):
                result = self.observer.log_limit_checks(messages, compacted=False, budget=budget)
                require(result and result["through_turn"] == self.calls and result["budget"] == budget)
                rows = result["pages"]
                if budget is None:
                    current = []
                    for row in rows:
                        require(row.pop("note") and row["turn"] == self.calls)
                        current.append(row)
                    self.pages.extend(current)
                else:
                    ref = [r for r in current if r["available"] <= budget < r["matched"]]
                    require(
                        holmes_io._same_json([{k: v for k, v in r.items() if k != "note"} for r in rows], ref)
                    )
                    self.samples["at_100"] += len(ref)
                    self.samples["batches_at_100"] += bool(ref)
        return super()._complete(messages=messages, stream=stream, **kwargs)


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    checks = synthetic(lab.source.pinned._load(source))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    counts = Counter()
    # Freeze the observed learning coordinates so a shared parser regression
    # cannot silently delete both the archive and observer results.
    crossings = set()
    for run_id, h, archive in stream.trial.histories():
        before = stream._Replay(h, archive)
        after = _Reader(h, archive)
        sizes = before.drive(plain)
        require(after.drive(observed) == sizes)
        require(before.issued == after.issued and before.receipts == after.receipts)
        expected = _expected(h, archive)
        require(holmes_io._same_json(after.pages, expected))
        crossings.update(
            (run_id, p["issued"], p["matched"], p["available"], p["shown"])
            for p in expected
            if p["available"] <= 100 < p["matched"]
        )
        counts.update(sizes)
        counts.update(after.samples)
        counts["pages"] += len(expected)
        counts["with_pages"] += bool(expected)
        counts["runs_at_100"] += bool(after.samples["at_100"])
    require(
        counts["runs"] == 24
        and counts["batches"] == counts["batches_checked"] == 451
        and counts["tool_replies"] == 898
    )
    require(counts["pages"] == 14 and counts["with_pages"] == 4 and counts["batches_at_100"] == 4)
    require(
        crossings
        == {
            ("FL06-r1", 40, 517, 28, 6),
            ("FL07-r2", 30, 111, 96, 1),
            ("FL07-r2", 32, 109, 93, 1),
            ("FL07-r2", 34, 101, 85, 1),
            ("FL10-r2", 34, 240, 42, 40),
        }
    )
    return {"synthetic": checks, "learning": counts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    try:
        print(json.dumps(run(parser.parse_args().source), sort_keys=True))
    except Exception:  # noqa: BLE001 - keep all archived content private
        parser.exit(2, "Failed to verify display comparisons.\n")
