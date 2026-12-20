"""Compare local incident tool pointers. No grades, raw reports or case identifiers leave the audit."""

from __future__ import annotations

import argparse
import json
import math
import re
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


def _without_remaining():
    first = incident_drift.first_tools
    return patch.object(incident_drift, "first_tools", lambda raw, entry, remaining=None: first(raw, entry))


def _published(source, directory, old, followup, additional=False):
    from scripts import trajectory_review

    with patch.object(trajectory_review, "uuid", SimpleNamespace(uuid4=lambda: uuid.UUID(int=1))):
        mode = nullcontext()
        if old and additional:
            mode = _without_remaining()
        elif old and followup:
            mode = patch.object(incident_drift, "_followup", return_value="")
        elif old:
            mode = patch.object(incident_drift, "overview", lambda raw, entry, original: original)
        with mode:
            start = time.perf_counter()
            trajectory_review.prepare(source, directory)
            elapsed = 1000 * (time.perf_counter() - start)
    return elapsed


def _compare_pages(source, directory, extra, reverse, *, followup=False, additional=False):
    elapsed = {}
    for side in ("after", "before") if reverse else ("before", "after"):
        elapsed[side] = _published(source, directory / side, side == "before", followup, additional)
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
            # A page gaining its first tool section gains one explicit header
            # above the independent base-rule count. Do not normalize other text.
            from triage.incident_overview import TOOL_SUMMARY

            heading = (TOOL_SUMMARY + "\n\n").encode()
            if not followup and heading not in left:
                require(right.count(heading) == 1)
                right = right.replace(heading, b"", 1)
        require(left == right)
    return elapsed, len(paths)


def _timings(samples):
    return {
        "median": round(statistics.median(samples), 2),
        "p95": round(sorted(samples)[math.ceil(0.95 * len(samples)) - 1], 2),
        "max": round(max(samples), 2),
    }


def _check_additional(raw, entry, first, primary, original, more, *, shown_logs=()):
    """Independently verify every printed coordinate in the fixed learning cohort."""
    history = holmes_io.evidence_history(raw)
    calls, _ = holmes_io.completed_tools(history)
    ids = list(calls)
    archive = raw["tool_calls"]
    locator = decision_drift.locate(history, compacted=False)
    require(locator)
    expected = {
        (r["turn"], r["issued"]) for r in decision_drift.verified_actions(locator) if r["issued"] is not None
    }
    shown = {(row["turn"], row["issued"]) for row in first} if primary else set()
    if original:
        for hint in entry["hints"]:
            require(archive[hint["call"] - 1]["tool_call_id"] == ids[hint["issued"] - 1])
            shown.add((hint["turn"], hint["issued"]))
    added = []
    warnings, heading, evidence = more.partition(incident_drift._LATER_LOGS)
    for line in warnings.splitlines():
        if not line.startswith("- "):
            continue
        m = re.fullmatch(r"- 第 (\d+) 轮发出 #(\d+)，.*（归档 #(\d+)）", line)
        require(m)
        turn, issued, slot = map(int, m.groups())
        require(1 <= issued <= len(ids) and 1 <= slot <= len(archive))
        require(archive[slot - 1]["tool_call_id"] == ids[issued - 1])
        added.append((turn, issued))
    require(added == sorted(expected - shown))
    times = [
        a
        for a in decision_drift.verified_actions(locator)
        if a["kind"] == "literal_log_time" and (a["turn"], a["issued"]) in added
    ]
    # This cohort fits the existing batch limits. Reconstruct each visible prefix
    # independently and verify that only first rows, including ties, were published.
    pages = incident_drift._links(raw, times, first_log_rows_only=True) if times else []
    if times:
        _prefix_check(history, times, pages, first_log_rows_only=True)
    require(heading + evidence == incident_drift._render(pages, earlier=set(shown_logs)))
    return Counter(
        listed_before=len(shown & expected),
        listed_after=len(expected),
        extra_positions=len(added),
        extra_time_sources=len(times),
        extra_time_links=len(pages),
        extra_time_pages=len({p["issued"] for p in pages} - set(shown_logs)),
        extra_time_hits=sum(bool(p.get("hits")) for p in pages),
    )


def bundles(*, followup=False, additional=False):
    """Two disposable real local review directories per record. Alternate which arm runs first."""
    from scripts import trajectory_cost

    times = {"before": [], "after": [], "delta": []}
    totals = Counter()
    for index, (case, raw) in enumerate(redecision._records()):
        entry = review_queue.local_entry(raw)
        remaining = []
        rows = incident_drift.first_tools(raw, entry, remaining=remaining)
        require(rows is not None)
        original = review_queue.first_visible(entry)
        primary = incident_drift._addition(rows, entry, original)
        sources = incident_drift._sources(rows, entry, original) if primary else []
        pages = incident_drift._links(raw, sources) if sources else []
        later = incident_drift._render(pages)
        extra = later if followup else primary + ("\n" + later if later else "")
        if additional:
            shown = {p["issued"] for p in pages if "shown" in p}
            extra = incident_drift._remaining(raw, remaining, entry, original, shown=shown)
            totals.update(_check_additional(raw, entry, rows, primary, original, extra, shown_logs=shown))
        source = trajectory_cost.DEFAULT / (case + ".json")
        require(holmes_io._same_json(raw, holmes_io.read_response(source)))
        with tempfile.TemporaryDirectory(prefix="incident-pair-") as tmp:
            # Freeze the two earlier comparisons to their pre-extension output.
            mode = nullcontext() if additional else _without_remaining()
            with mode:
                elapsed, files = _compare_pages(
                    source, Path(tmp), extra, index % 2, followup=followup, additional=additional
                )
        require(holmes_io._same_json(raw, holmes_io.read_response(source)))
        for key in elapsed:
            times[key].append(elapsed[key])
        times["delta"].append(elapsed["after"] - elapsed["before"])
        totals.update(
            runs=1,
            changed=int(bool(extra)),
            files=files,
            first_actions=len(rows) if primary else 0,
            later_pages=len({p["issued"] for p in pages}),
        )
    return {"publication": totals, "ms": {key: _timings(samples) for key, samples in times.items()}}


def _counts(sources, pages):
    meta = [p for p in pages if "projection" in p]
    logs = [p for p in pages if "shown" in p]
    require(len(meta) + len(logs) == len(pages))
    counts = Counter(
        sources=len(sources),
        represented=len({p["prior_issued"] for p in pages}),
        links=len(pages),
        pages=len({p["issued"] for p in pages}),
        with_pages=int(bool(pages)),
        metadata_sources=sum(s["kind"] == "metadata_path" for s in sources),
        time_sources=sum(s["kind"] == "literal_log_time" for s in sources),
        log_pages_omitted=len({p["issued"] for p in logs if p["shown"] < p["available"]}),
    )
    for group, rows, checks in [
        (
            "meta",
            meta,
            {
                "attempt": lambda p: p["first_attempt"],
                "other_path": lambda p: p["first_attempt"] and p["projection"] == "not_projected",
                "other_nonempty": lambda p: p.get("other_verified"),
                "value": lambda p: p["first_value"],
                "value_later": lambda p: p["first_value"] and not p["first_attempt"],
                "value_named": lambda p: p["first_value"] and p["values"]["named"],
            },
        ),
        (
            "log",
            logs,
            {
                "rows": lambda p: p["first_rows"],
                "hits": lambda p: p["first_text"],
                "no_condition": lambda p: p["test"] == "no_condition",
                "not_checked": lambda p: p["test"] == "unverified",
                "miss": lambda p: p["first_rows"] and p.get("hits") == 0,
            },
        ),
    ]:
        for key, test in checks.items():
            counts[group + "_" + key] = len({p["prior_issued"] for p in rows if test(p)})
    return counts


def _prefix_check(history, sources, pages, *, first_log_rows_only=False):
    from triage import drift_log_followup, drift_metadata_followup

    visible = []
    turn = 0
    for i, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        turn += 1
        if turn <= sources[0]["turn"] + 1:
            continue
        visible.extend(drift_metadata_followup.latest(history[:i], sources)["pages"])
        logs = drift_log_followup.latest(history[:i], sources, turn - 1)
        visible.extend(p for p in logs if not first_log_rows_only or p["first_rows"])
    expected = sorted(visible, key=lambda p: (p["issued"], p["prior_issued"]))
    actual = [{k: v for k, v in p.items() if k not in {"archive", "other_verified"}} for p in pages]
    require(holmes_io._same_json(expected, actual))


def evidence():
    counts, times = Counter(), []
    for _, raw in redecision._records():
        before = digest(raw)
        entry = review_queue.local_entry(raw)
        old = review_queue.first_visible(entry)
        rows = incident_drift.first_tools(raw, entry)
        require(rows is not None)
        counts["runs"] += 1
        if not incident_drift._addition(rows, entry, old):
            continue
        counts["added"] += 1
        sources = incident_drift._sources(rows, entry, old)
        if not sources:
            continue
        start = time.perf_counter()
        pages = incident_drift._links(raw, sources)
        times.append(1000 * (time.perf_counter() - start))
        _prefix_check(holmes_io.history(raw), sources, pages)
        counts.update(_counts(sources, pages))
        require(before == digest(raw))
    return {"followup": counts, "ms": _timings(times) if times else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--bundles", action="store_true", help="exercise paired single-record publication")
    mode.add_argument(
        "--evidence", action="store_true", help="verify later pages against every visible prefix"
    )
    mode.add_argument("--followup", action="store_true", help="compare publication with first pointers alone")
    mode.add_argument("--additional", action="store_true", help="compare supplemental cross-turn notes only")
    args = parser.parse_args()
    if args.bundles or args.followup or args.additional:
        result = bundles(followup=args.followup, additional=args.additional)
    else:
        result = evidence() if args.evidence else run()
    print(json.dumps(result, sort_keys=True))
