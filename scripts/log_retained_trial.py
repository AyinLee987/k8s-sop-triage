"""Which retrieval strategy can supply a missing counterexample to a frontend clean-log claim?

Only synthetic logs and a fixed report. Never send row identities or hidden
content to the reviewer. Preserve its decisions for both acquisition methods.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_coverage_pair as pair
from scripts import log_retained_repro as retained
from scripts import log_stages_repro as stages
from scripts import log_window_repro as pinned
from triage import (
    holmes_io,
    log_coverage,
    log_funnel,
    trajectory,
    visible_failures,
    wording,
)
from triage.log_preview import split_output

_START, _END = pinned._at(0), pinned._at(1000)
# First input, later independent input, ceiling of the second response.
CASES = {
    "neither": ("quiet", "quiet", 3),
    "both": ("pair", "pair", 3),
    "first_only": ("pair", "quiet", 3),
    "later_only": ("quiet", "pair", 3),
    "different_requests": ("different", "different", 3),
    "different_sessions": ("session", "session", 3),
    "completion_only": ("completion", "completion", 3),
    "split_across_pages": ("error_last", "completion", 3),
    "still_limited": ("pair", "pair", 2),
}


def _require(condition):
    if not condition:
        raise ValueError("inconsistent synthetic log expansion")


def _rows(kind):
    identity = {
        "http.req.id": "synthetic-id",
        "http.req.method": "GET",
        "http.req.path": "/",
        "session": "synthetic-session",
    }
    error = {**identity, "message": "request error", "error": "synthetic detail", "severity": "error"}
    completed = {**identity, "message": "request complete", "http.resp.status": 500, "http.resp.took_ms": 12}
    if kind == "different":
        completed["http.req.id"] = "different-request"
    if kind == "session":
        completed["session"] = "different-session"
    a, b, tail = ({"message": "synthetic " + msg} for msg in ("normal", "idle", "heartbeat"))
    if kind == "error_last":
        # The first page ends with the error. Only a subsequent independent page has the completion.
        items = [(50, a), (100, b), (200, error)]
    else:
        items = [
            (200, a if kind in ("quiet", "completion") else error),
            (201, b if kind == "quiet" else completed),
            (750, tail),
        ]
    return [(pinned._at(ms), json.dumps({**item, "timestamp": pinned._at(ms)})) for ms, item in items]


def _wire(rows):
    return "\n".join(f"[{stages.POD}/server] {stamp} {text}" for stamp, text in rows)


def _plan(first, ceiling):
    """The decision sees only the first response and the fixed display budget."""
    params, status, text = first
    totals = log_funnel.visible_totals(params, text)
    _require(
        status == "success"
        and totals
        and not totals["multiple_containers"]
        and totals["shown"] == params["limit"] < totals["available"]
        and type(ceiling) is int
        and ceiling > params["limit"]
    )
    return min(totals["available"], ceiling)


def _check_page(page, rows, limit, clock):
    params, status, text = page
    expected = {
        "namespace": "boutique",
        "pod_name": stages.POD,
        "start_time": _START,
        "end_time": _END,
        "filter": None,
        "exclude_filter": None,
        "limit": limit,
    }
    body, footer = split_output(text)
    stamp = clock.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    _require(
        status == "success"
        and holmes_io._same_json(params, expected)
        and body.splitlines() == [line for _, line in rows[-limit:]]
        and footer.splitlines().count(f"- Query executed at: {stamp} (UTC)") == 1
        and log_funnel.visible_totals(params, text)
        == {
            "shown": limit,
            "total": 3,
            "available": 3,
            "multiple_containers": False,
        }
    )


def _review(pages):
    """Neither the experiment name nor the source of the second page is part of this input."""
    raw = pair._trace(pages)
    trace = trajectory.review(raw)
    view = log_coverage.inspect(raw, trace)
    draft = wording.plan(raw, trace, None, view, None)
    preview = wording.preview(raw, draft)
    _require(
        trace["state"] in ("no_flags", "review")
        and len(log_funnel.pages(raw, trace)) == len(pages)
        and not any(f["action"] in ("reopen", "qualify") for f in trace["findings"])
    )
    edit = None
    if draft:
        (edit,) = draft["edits"]
        _require(preview and edit["field"] == "not_causes.0.why")
    hits = [item["counterexample"] for item in (view or {}).get("items", []) if "counterexample" in item]
    witness = None
    if hits:
        (fact,) = hits
        witness = {k: fact[k] for k in ("call", "visible_from", "error_line", "completion_line")}
    return {
        "draft": edit["code"] if edit else None,
        "citations": edit["calls"] if edit else [],
        "witness": witness,
        "pages_with_500": [f["call"] for f in visible_failures.inspect(raw, trace) if f["http_500"]],
    }


def _trial(api, initial, later, budget):
    rows = _rows(initial)
    seen = []

    def decide(first):
        limit = _plan(first, budget)
        seen.append(limit)
        return limit

    sample = retained.capture(
        api,
        _wire(rows),
        pod=stages.POD,
        start_time=_START,
        end_time=_END,
        now=stages._Clock.now(UTC),
        expanded_now=pair._LaterClock.now(UTC),
        limit=1,
        expanded_limit=decide,
    )
    (limit,) = seen
    first, expanded = sample["first"], sample["expanded"]
    _require(
        sample["input_count"] == 3
        and sample["eligible_rows"] == (1, 2, 3)
        and sample["initial_rows"] == (3,)
        and sample["expanded_rows"] == (1, 2, 3)[-limit:]
    )
    _check_page(first, rows, 1, stages._Clock)
    _check_page(expanded, rows, limit, pair._LaterClock)
    # The later input is not even constructed until after selecting the limit.
    new_rows = _rows(later)
    fresh = stages.render_wire(api, dict(expanded[0]), _wire(new_rows), clock=pair._LaterClock)
    _check_page(fresh, new_rows, limit, pair._LaterClock)
    if initial == later:
        # Equality is a test of the retained formatter against the real fetch
        # path. It does not establish batch identity for independent reads.
        _require(expanded == fresh)
    return (
        first,
        fresh,
        {
            "second_limit": limit,
            "new_original_rows": len(set(sample["expanded_rows"]) - set(sample["initial_rows"])),
            "initial_pair": initial == "pair",
            "later_pair": later == "pair",
            "first": _review([first]),
            "expanded": _review([first, expanded]),
            "refetched": _review([first, fresh]),
        },
    )


def reproduce(source):
    api = pinned._load(source)
    pages, cases = {}, {}
    for name, args in CASES.items():
        first, fresh, cases[name] = _trial(api, *args)
        pages[name] = (first, fresh)
    # The four primary arms have identical visible prefixes. Even both
    # messages cannot distinguish the first batch under the same later input.
    for a, b in (("neither", "first_only"), ("both", "later_only")):
        _require(pages[a] == pages[b])
    _require(pages["both"][0] == pages["neither"][0])
    return {
        "version": 1,
        "sha": pinned.SHA,
        "synthetic": True,
        "first_limit": 1,
        "window_ms": [0, 1000],
        "query_gap_s": pair._GAP_S,
        "cases": cases,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        if args.out.exists() or args.out.is_symlink():
            cli.error("choose an unused output path")
        result = reproduce(args.source)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, allow_nan=False, indent=2) + "\n")
    except (ImportError, OSError, ValueError, TypeError, KeyError, AttributeError):
        cli.exit(2, "Cannot verify the synthetic retained-page trial or save the counts.\n")
    print(json.dumps({"cases": len(result["cases"])}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
