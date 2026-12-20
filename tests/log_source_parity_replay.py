"""Rule out two identical parsed input streams where visible counts contradict them.

No attribution: non-identical inputs can still overlap, and compatibility with
these necessary conditions never demonstrates that two reads were identical.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_source_overlap_replay as previous

from triage import holmes_io, log_preview, log_severity
from triage.redecision import require


def conflict(row, lines):
    available = row["available"]
    removed = row["losses"]
    require(available == len(lines) + row["omitted"] and row["total"] == available + sum(removed.values()))
    if row["total"] % 2:
        return "total"
    for step in ("include", "exclude", "time"):
        if removed[step] % 2:
            return step
    require(not available % 2)
    # Every unpaired text needs at least one more occurrence in the hidden prefix.
    # Even if it fits, nothing guarantees those are the actual omitted records.
    if sum(n % 2 for n in Counter(lines).values()) > row["omitted"]:
        return "positions"
    return None


def _signal(text):
    if log_severity._group(text) == "alert":
        return True
    if len(text) > log_severity._MAX_LINE or log_severity._too_deep(text):
        return False
    try:
        status = holmes_io.parse_object(text).get("http.resp.status")
    except (ValueError, OverflowError, RecursionError):
        return False
    return type(status) is int and 500 <= status < 600


def inspect(row, call):
    body = previous.selection._lines(row, call)
    lines = log_preview.split_output(call["result"]["data"])[0].splitlines()
    require(len(body) == len(lines))
    repeated = {v for v, n in Counter(lines).items() if n >= 2}
    signals = {s for s, text in zip(lines, body, strict=True) if _signal(text)}
    pairs = previous._stats(list(enumerate(lines)))["all_adjacent_pages"]
    reason = conflict(row, lines)
    result = Counter(
        pages=1,
        repeat_pages=bool(repeated),
        adjacent_pairs=pairs,
        signal_pages=bool(signals),
        repeated_signal_pages=bool(repeated & signals),
    )
    if reason:
        result["ruled_out_" + reason] += 1
    else:
        result.update(
            compatible=1,
            compatible_repeats=bool(repeated),
            compatible_signal=bool(signals),
            compatible_repeat_signal=bool(repeated & signals),
            compatible_adjacent=pairs,
        )
    return result


def run():
    audit = previous.selection.peers.audit
    counts = {key: Counter() for key in ("displayed", "omitted", "all")}
    sources = ((audit.pilots._tools(raw) for _, raw in audit.pilots._verified()), audit.archive._records())
    traces = 0
    for records in sources:
        for messages, calls in records:
            traces += 1
            for row in previous.selection.peers.handoff._trace(messages, calls):
                if not row.get("shown"):
                    continue
                values = inspect(row, calls[row["call"] - 1])
                for group in ("all", row["state"]):
                    counts[group].update(values)
    require(traces == 63 and counts["all"]["pages"] == 1036)
    for group in counts.values():
        require(
            group["pages"]
            == group["compatible"] + sum(v for k, v in group.items() if k.startswith("ruled_out_"))
        )
    return counts


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never echo an archive line on failure
        sys.exit("Could not verify source parity on the archived pages.")
