"""Compare local incident tool pointers. No grades, raw reports or case identifiers leave the audit."""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import tempfile
import time
import uuid
from collections import Counter
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import incident_drift, redecision, review_queue
from triage import decision_drift, holmes_io
from triage.redecision import digest, require


def compare(entry, current):
    """Coordinates only. Sharing an action does not imply the checks diagnose the same problem."""
    visible = entry["hints"] if review_queue.first_visible(entry) else []
    earliest = min((h["visible_from"] for h in visible), default=None)
    old = {(h["turn"], h["call"]) for h in visible if h["visible_from"] == earliest}
    all_old = {(h["turn"], h["call"]) for h in visible}
    extra = {(h["turn"], h["call"]) for k in ("column_checks", "filter_checks") for h in entry.get(k, [])}
    new = {(a["turn"], a["archive"]) for a in current or ()}
    require(len(new) == len(current or ()))
    # Both map uniquely to the original tool ID. Check the issue-order alignment as well.
    issued = {a["archive"]: a["issued"] for a in current or ()}
    require(all(issued.get(h["call"], h["issued"]) == h["issued"] for h in visible))
    counts = Counter(
        runs=1,
        old_runs=int(bool(old)),
        old_first=len(old),
        old_all=len(all_old),
        unverified=int(current is None),
        current_runs=int(bool(new)),
        current_first=len(new),
        old_first_overlap=len(new & old),
        old_all_overlap=len(new & all_old),
        available_overlap=len(new & (all_old | extra)),
        new_to_hints=len(new - all_old),
        new_to_available=len(new - all_old - extra),
        cases_beyond_available=int(bool(new - all_old - extra)),
        old_first_other=len(old - new),
    )
    for row in current or ():
        counts["via_" + row["verified_by"]] += 1
        counts["archive_moved"] += int(row["archive"] != row["issued"])
        if (row["turn"], row["archive"]) not in all_old:
            counts["added_" + row["kind"]] += 1
    if current is None:
        group = "withheld"
    elif not new or not old:
        group = "old_only" if old else "new_only" if new else "neither"
    elif min(new)[0] != min(old)[0]:
        group = "earlier" if min(new)[0] < min(old)[0] else "later"
        if group == "earlier":
            counts["turns_earlier_" + str(min(old)[0] - min(new)[0])] += 1
    elif old == new:
        group = "same"
    else:
        group = "more_ties" if old < new else "other_overlap"
    counts["case_" + group] += 1
    return counts


def run():
    totals, elapsed = Counter(), []
    for _, raw in redecision._records():
        before = digest(raw)
        entry = review_queue.local_entry(raw)
        start = time.perf_counter()
        current = incident_drift.first_tools(raw, entry)
        elapsed.append(1000 * (time.perf_counter() - start))
        history = holmes_io.evidence_history(raw)
        report = decision_drift.locate(history, compacted=False)
        require(report and digest(raw) == before)
        first = [row for row in decision_drift.first_verified(report) if row["issued"] is not None]
        totals["locator_first"] += len(first)
        totals["locator_runs"] += int(bool(first))
        if current is not None:
            require(len(current) == len(first))
            events, _ = holmes_io.completed_tools(history)
            for row, actual in zip(first, current, strict=True):
                require(
                    all(
                        row[k] == actual[k]
                        for k in ("turn", "issued", "kind", "verified_from", "verified_by")
                    )
                )
                require(
                    raw["tool_calls"][actual["archive"] - 1]["tool_call_id"]
                    == list(events)[row["issued"] - 1]
                )
        totals.update(compare(entry, current))
    require(totals["runs"] == 24)
    return {"coverage": totals, "ms": _timings(elapsed)}


def _published(source, directory, old):
    from scripts import trajectory_review

    with patch.object(trajectory_review, "uuid", SimpleNamespace(uuid4=lambda: uuid.UUID(int=1))):
        mode = (
            patch.object(incident_drift, "overview", lambda raw, entry, original: original)
            if old
            else nullcontext()
        )
        with mode:
            start = time.perf_counter()
            trajectory_review.prepare(source, directory)
            elapsed = 1000 * (time.perf_counter() - start)
    return elapsed


def _compare_pages(source, directory, extra, reverse):
    elapsed = {}
    for side in ("after", "before") if reverse else ("before", "after"):
        elapsed[side] = _published(source, directory / side, side == "before")
    old = directory / "before"
    new = directory / "after"
    paths = {p.relative_to(old) for p in old.rglob("*") if p.is_file()}
    require(paths == {p.relative_to(new) for p in new.rglob("*") if p.is_file()})
    page = Path("local/overview.md")
    require(page in paths)
    for path in paths:
        left, right = (old / path).read_bytes(), (new / path).read_bytes()
        if path == page and extra:
            added = (extra + "\n").encode()
            require(right.count(added) == 1)
            right = right.replace(added, b"", 1)
        require(left == right)
    return elapsed, len(paths)


def _timings(samples):
    return {
        "median": round(statistics.median(samples), 2),
        "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2),
        "max": round(max(samples), 2),
    }


def bundles():
    """Two disposable real local review directories per record. Alternate which arm runs first."""
    from scripts import trajectory_cost

    times = {"before": [], "after": [], "delta": []}
    totals = Counter()
    for index, (case, raw) in enumerate(redecision._records()):
        entry = review_queue.local_entry(raw)
        rows = incident_drift.first_tools(raw, entry)
        require(rows is not None)
        extra = incident_drift._addition(rows, entry, review_queue.first_visible(entry))
        source = trajectory_cost.DEFAULT / (case + ".json")
        require(holmes_io._same_json(raw, holmes_io.read_response(source)))
        with tempfile.TemporaryDirectory(prefix="incident-pair-") as tmp:
            elapsed, files = _compare_pages(source, Path(tmp), extra, index % 2)
        require(holmes_io._same_json(raw, holmes_io.read_response(source)))
        for key in elapsed:
            times[key].append(elapsed[key])
        times["delta"].append(elapsed["after"] - elapsed["before"])
        totals.update(runs=1, changed=int(bool(extra)), files=files, shown=len(rows) if extra else 0)
    return {"publication": totals, "ms": {key: _timings(samples) for key, samples in times.items()}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--bundles", action="store_true", help="also exercise paired single-record publication"
    )
    args = parser.parse_args()
    print(json.dumps(bundles() if args.bundles else run(), sort_keys=True))
