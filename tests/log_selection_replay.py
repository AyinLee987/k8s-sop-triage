"""Isolate one pinned text filter on all verified visible log lines.

No historical regular expressions, time selection, limit or cluster access.
Occurrences can repeat across pages. Never reconstruct undisplayed inputs.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_null_followups as peers

from scripts import log_window_repro as pinned
from triage import holmes_io, log_pages, log_preview, log_severity, recommendation_match

_LABEL = re.compile(r'"taskName"\s*:\s*(null)(?=\s*[,}])')
_EVENT = r"\[Recv ListRecommendations\]"


def _require(ok):
    if not ok:
        raise ValueError("unverified control")


def _inspect(line):
    """Identify the event before looking for null. Only substitute a verified scalar."""
    subtype = "other"
    obj = None
    if line.lstrip().startswith("{"):
        obj = holmes_io.parse_object(line)
        if recommendation_match.identifiers(obj) is not None:
            subtype = "list"
    level = log_severity._group(line)
    if "null" not in line.lower():
        return subtype, level, line
    _, checked_level, recognized = peers._marker(line)
    match = _LABEL.search(line)
    _require(
        obj and match and checked_level == level and recognized == (subtype == "list")
    )
    # Preserve all bytes other than the one metadata value, including timestamp
    # precision. The same counterfactual must be parseable as the same event.
    changed = line[: match.start(1)] + '"probe"' + line[match.end(1) :]
    updated = holmes_io.parse_object(changed)
    _require(
        holmes_io._same_json(updated, {**obj, "taskName": "probe"})
        and log_severity._group(changed) == level
        and recommendation_match.identifiers(updated)
        == recommendation_match.identifiers(obj)
    )
    return subtype, level, changed


def _kept(api, lines, *, include=None, exclude=None):
    """Stable synthetic time keys distinguish repeated or identical lines."""
    params = api.FetchPodLogsParams(
        namespace="offline", pod_name="offline", filter=include, exclude_filter=exclude
    )
    logs = [
        api.StructuredLog(timestamp_ms=i, container=None, content=line)
        for i, line in enumerate(lines, 1)
    ]
    kept, before, fallback, ex_fallback, missed, removed = api.filter_logs(logs, params)
    _require(
        not fallback
        and not ex_fallback
        and before == len(kept) == len(lines) - missed - removed
        and all(log.content == lines[log.timestamp_ms - 1] for log in kept)
    )
    indexes = [log.timestamp_ms - 1 for log in kept]
    _require(indexes == sorted(set(indexes)))
    return set(indexes)


def _compare(api, lines):
    indexed = list(map(_inspect, lines))
    events = {i for i, (kind, _, _) in enumerate(indexed) if kind == "list"}
    alerts = {i for i, (_, level, _) in enumerate(indexed) if level == "alert"}
    changed = [alt for _, _, alt in indexed]
    marked = {i for i, value in enumerate(changed) if lines[i] != value}
    control = _kept(api, lines)
    broad = _kept(api, lines, exclude="null")
    isolated = _kept(api, changed, exclude="null")
    narrow = _kept(api, lines, include=_EVENT)
    both = _kept(api, lines, include=_EVENT, exclude="null")
    _require(
        control == set(range(len(lines)))
        and isolated == control
        and control - broad == marked
        and both == broad & narrow
    )
    return Counter(
        pages=1,
        displayed=len(control),
        blank=sum(not line.strip() for line in lines),
        alerts=len(alerts),
        unknown=sum(level == "unknown" for _, level, _ in indexed),
        list_pages=int(bool(events)),
        list_rows=len(events),
        removed_pages=int(bool(marked)),
        removed=len(control - broad),
        alerts_removed=len(alerts - broad),
        lists_removed=len(events - broad),
        lists_restored_by_metadata_change=len(events & (isolated - broad)),
        event_filter_rows=len(narrow),
        event_filter_lists=len(narrow & events),
        event_filter_and_exclusion_lists=len(both & events),
    )


def _lines(row, call):
    result = call["result"]
    params = result["params"]
    body, footer = log_preview.split_output(result["data"])
    _require(
        log_pages.archived_output(call, body, footer, params)
        and not log_preview.clipped(body)
        and body.splitlines() == body.split("\n")
    )
    lines = []
    for line in body.splitlines():
        if row["multiple_containers"]:
            # Pinned format_logs appends this display prefix after filtering.
            prefix, sep, line = line.partition(": ")
            pod, slash, container = prefix.partition("/")
            _require(
                sep
                and slash
                and pod == params["pod_name"]
                and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", container)
            )
        else:
            _require(not re.match(r"^[a-z0-9.-]+/[a-z0-9-]+: ", line))
        # A displayed container prefix may legitimately have empty content.
        _require(line.strip() or row["multiple_containers"])
        lines.append(line)
    _require(len(lines) == row["shown"])
    return lines


def run(source):
    api = pinned._load(source)
    audit = peers.audit
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    by_source = {}
    by_display = {"single": Counter(), "multiple": Counter()}
    for source_name, records in groups.items():
        counts = by_source[source_name] = Counter()
        for messages, calls in records:
            pages = peers.handoff._trace(messages, calls)
            counts.update(traces=1, calls=len(pages))
            found = False
            for row in pages:
                if not row.get("shown"):
                    continue
                lines = _lines(row, calls[row["call"] - 1])
                result = _compare(api, lines)
                counts.update(result)
                by_display[
                    "multiple" if row["multiple_containers"] else "single"
                ].update(result)
                found |= bool(result["list_pages"])
            counts["traces_with_list"] += found
    totals = Counter()
    for counts in by_source.values():
        totals.update(counts)
    _require(
        totals["traces"] == 63 and totals["calls"] == 1387 and totals["pages"] == 1036
    )
    return {
        "version": 1,
        "sha": pinned.SHA,
        "model_calls": 0,
        "visible_only": True,
        "counts": totals,
        "by_source": by_source,
        "by_display": by_display,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - upstream errors can expose log contents
        sys.exit("Could not verify the frozen log controls.")
