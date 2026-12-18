"""Map public request numbers to archive positions only *after* localization.

Use the hash-locked cohort. Only the mapping and aggregate collision counts
leave this step. A matching identifier does not verify the archived result.
"""

from __future__ import annotations

import re
from collections import Counter

from scripts import redecision, tool_coach_replay
from triage import holmes_io
from triage.redecision import digest, require


def positions(history, saved):
    issued, replies = holmes_io.completed_tools(history)
    aligned = tool_coach_replay._requests(history, saved)
    require(len(issued) == len(saved) == len(aligned))
    numbers = []
    by_archive = {slot: (name, params) for slot, _, name, params in aligned}
    counts = Counter()
    for n, (cid, (slot, _, tool, params)) in enumerate(zip(issued, aligned, strict=True), 1):
        row = saved[slot - 1]
        require(row["tool_call_id"] == cid and replies[cid]["name"] == row["tool_name"] == tool)
        numbers.append(slot)
        counts["calls"] += 1
        if slot == n:
            continue
        counts["changed"] += 1
        other, other_params = by_archive[n]
        if tool != other:
            counts["different_tool"] += 1
        elif tool == "fetch_pod_logs":
            counts["both_log"] += 1
            if params and other_params:
                pods = params.get("pod_name"), other_params.get("pod_name")
                if all(isinstance(pod, str) and pod for pod in pods) and pods[0] != pods[1]:
                    counts["different_pod"] += 1
    counts["runs"] = 1
    counts["changed_runs"] = int(counts["changed"] > 0)
    return numbers, counts


def attach(runs, fingerprints):
    by_name = {row["run"]: row for row in runs}
    require(len(by_name) == len(runs) and by_name.keys() == fingerprints.keys())
    counts = Counter()
    mappings = {}
    for label, history, archive in redecision.histories():
        if label not in by_name:
            continue
        require(label not in mappings and digest(history) == fingerprints[label])
        numbers, summary = positions(history, archive)
        require(len(numbers) == by_name[label]["calls"])
        mappings[label] = numbers
        counts.update(summary)
    require(mappings.keys() == by_name.keys())
    for label, numbers in mappings.items():
        by_name[label]["archive_by_issued"] = numbers
    return dict(sorted(counts.items()))


def label(text, numbers):
    """Annotate only generated numeric references. No archive values are interpolated."""

    def mark(match):
        issued = int(match[1] or match[2])
        require(1 <= issued <= len(numbers))
        slot = numbers[issued - 1]
        if slot == issued:
            return match[0]
        if match[2]:
            # The second number is the reply's ordinal. Never treat it as a request.
            return f"（调用 {issued}，回包 {match[3]}，归档 #{slot}）"
        return f"#{issued}（归档 #{slot}）"

    return re.sub(r"#([1-9][0-9]*)|（调用 ([1-9][0-9]*)，回包 ([1-9][0-9]*)）", mark, text)
