"""Reproduce pinned Holmes empty-page hints with synthetic logs only.

Matched precedes exclusion and time filtering. Remaining already reflects
both. An unparseable container clock can pass the time filter, so surviving
that stage alone never proves membership of a time window.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_window_repro as pinned
from triage.log_preview import split_output
from triage.log_stages import parse_page

POD = "frontend-synthetic"
PAIR = ("exclude_restores", "exclude_still_empty")


@dataclass(frozen=True)
class Case:
    # Relative container milliseconds and a private synthetic message.
    rows: tuple[tuple[int | None, str], ...]
    include: str | None = "error"
    exclude: str | None = None
    window: bool = True
    limit: int = 5


def examples():
    outside = ((-200, "error"), (1200, "error"))
    return {
        "no_text_match": Case(((250, "ok"), (1200, "ok"))),
        "exclude_all": Case(((250, "error retry"), (500, "error retry")), exclude="retry"),
        "time_drop": Case(outside),
        "time_without_text": Case(outside, include=None),
        "exclude_only": Case(((250, "retry"), (1500, "ok")), include=None, exclude="retry"),
        "unfiltered": Case(outside, include=None, window=False),
        "literal_noop": Case(((-200, "error"), (250, "ok")), exclude="null"),
        # Same times, messages, parameters and visible baseline. Only the
        # placement of the excluded line relative to the window changes.
        PAIR[0]: Case(((-200, "error"), (250, "error null"), (1200, "ok")), exclude="null"),
        PAIR[1]: Case(((-200, "error"), (250, "ok"), (1200, "error null")), exclude="null"),
        "missing_prefix": Case(((None, "error"), (1200, "error"))),
        "limited": Case(
            (
                (-50, "error"),
                (0, "error"),
                (200, "ok"),
                (350, "error retry"),
                (700, "error"),
                (1000, "error"),
            ),
            exclude="retry",
            limit=1,
        ),
        "empty_source": Case(()),
    }


def variants(case):
    """Independent interventions, each starting from the original query."""
    yield "baseline", case
    if case.include:
        yield "without_filter", replace(case, include=None)
    if case.exclude:
        yield "without_exclude_filter", replace(case, exclude=None)
    if case.window:
        yield "without_time", replace(case, window=False)


def _input(case):
    lines = []
    occurrence = Counter()
    for ms, message in case.rows:
        occurrence[message] += 1
        stamp = "" if ms is None else pinned._at(ms) + " "
        payload = json.dumps({"occurrence": occurrence[message], "message": message})
        lines.append(f"[{POD}/server] {stamp}{payload}")
    return "\n".join(lines)


class _Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(pinned.BASE.timestamp() + 120, tz)


def render(api, case):
    """Return the real params, status and full synthetic tool page for an in-memory reader."""
    params = {
        "namespace": "boutique",
        "pod_name": POD,
        "start_time": pinned._at(0) if case.window else None,
        "end_time": pinned._at(1000) if case.window else None,
        "filter": case.include,
        "exclude_filter": case.exclude,
        "limit": case.limit,
    }
    return render_wire(api, params, _input(case), clock=_Clock)


def render_wire(api, params, lines, *, clock):
    """Render one independent fetch from synthetic kubectl output at a fixed clock."""
    def fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else lines)

    # The real fetch path calls filter_logs and add_metadata. Freeze only
    # the clock in the isolated verified code so matching pages are identical.
    with patch.dict(api.add_metadata.__globals__, datetime=clock):
        result = api.fetch_pod_logs(
            SimpleNamespace(_fetch_kubectl_logs=fetch), api.FetchPodLogsParams(**params)
        )
    if result.status not in ("success", "no_data") or not isinstance(result.data, str):
        raise ValueError("pinned synthetic fetch failed")
    return params, result.status, result.data


def _measure(api, page, case):
    """Cross-check the displayed metadata against the pinned filter's intermediate counts."""
    params, status, text = page
    logs = api._parse_kubectl_logs(None, _input(case)).logs
    rows, available, fallback, exclude_fallback, removed, excluded = api.filter_logs(
        logs, api.FetchPodLogsParams(**params)
    )
    total, shown = len(logs), len(rows)
    matched = total - removed
    after_text = matched - excluded
    body, footer = split_output(text)
    lines = footer.splitlines()
    expected = [f"Total logs found before filtering: {total}"]
    if case.exclude:
        expected.extend([f"     → Excluded: {excluded} logs", f"     → Remaining: {available} logs"])
    if shown < available:
        display = f"latest {shown} of {available} filtered logs ({available - shown} omitted)"
    else:
        display = f"all {shown} " + ("filtered " if available != total else "") + "logs"
    expected.append(f"Display: Showing {display}")
    hints = re.findall(r"(?m)^Result: (.*)$", footer)
    empty_hint = "No logs matched your filters" if case.include and total else "No logs found for this pod"
    if (
        total != len(case.rows)
        or fallback
        or exclude_fallback
        or not 0 <= shown <= available <= after_text <= matched <= total
        or body.splitlines() != [r.content for r in rows]
        or status != ("success" if shown else "no_data")
        or any(lines.count(line) != 1 for line in expected)
        or re.findall(r"Matched: (\d+) logs", footer) != ([str(matched)] if case.include else [])
        or hints != ([] if shown else [empty_hint])
    ):
        raise ValueError("inconsistent pinned stages or display")
    return {
        "status": status,
        "hint": hints[0] if hints else None,
        "total": total,
        "after_include": matched,
        "excluded": excluded,
        "after_text": after_text,
        "removed_by_time": after_text - available,
        "before_limit": available,
        "shown": shown,
        "omitted": available - shown,
        "shown_without_prefix_time": sum(r.timestamp_ms is None for r in rows),
    }


def reproduce(source):
    api = pinned._load(source)
    cases, pair = {}, []
    for name, case in examples().items():
        result = {
            "filter": case.include,
            "exclude_filter": case.exclude,
            "window_ms": [0, 1000] if case.window else None,
            "limit": case.limit,
        }
        limits = None
        for key, variant in variants(case):
            page = render(api, variant)
            if name in PAIR and key == "baseline":
                pair.append(page)
            measurement = result[key] = _measure(api, page, variant)
            query, status, content = page
            item = parse_page(query, content)
            if bool(item) != (status == "no_data") or (
                item
                and (item["total"], item["matched"], item["excluded"], item["outside"])
                != (
                    measurement["total"],
                    measurement["after_include"],
                    measurement["excluded"],
                    measurement["removed_by_time"],
                )
            ):
                raise ValueError("empty page does not reproduce the actual counts")
            if key == "baseline" and item:
                limits = result["empty_bounds"] = item["bounds"]
            elif limits:
                low, high = limits[
                    {
                        "without_filter": "without_include",
                        "without_exclude_filter": "without_exclude",
                        "without_time": "without_window",
                    }[key]
                ]
                if not low <= measurement["before_limit"] <= high:
                    raise ValueError("measured variant outside calculated bounds")
        cases[name] = result
    restored = [cases[name]["without_exclude_filter"]["shown"] for name in PAIR]
    if len(pair) != 2 or pair[0] != pair[1] or pair[0][1] != "no_data" or restored != [1, 0]:
        raise ValueError("counterfactual did not reproduce")
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "identical_baseline": list(PAIR),
        "cases": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path, help="Root of the pinned local source")
    inputs.add_argument("--installed", action="store_true", help="Use the pinned local installation")
    args = parser.parse_args(argv)
    try:
        result = reproduce(pinned.installed_root() if args.installed else args.source)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(
            2,
            f"Reproduction incomplete ({type(exc).__name__}). Check pins, dependencies and stage counts.\n",
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
