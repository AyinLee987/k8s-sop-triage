"""Report actions and observed evidence after verified hints. Never replay a stored request."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    coach_endpoint_recurrence,
    coach_feedback,
    coach_followup,
    coach_recurrence,
    holmes_io,
    service_targets,
)


def _counts(values):
    return dict(sorted(Counter(values).items()))


def summarize(checks):
    """Hints, model decisions and later calls have different denominators."""
    rows = [row for check in checks for row in check["rows"]]
    links = [(n, link) for n, check in enumerate(checks) for row in check["rows"] for link in row["later"]]
    evidence = [(n, link) for n, link in links if link["evidence"] != "none"]
    return {
        "runs": len(checks),
        "with_hints": sum(bool(check["hints"]) for check in checks),
        "hints": len(rows),
        "by_code": _counts(row["code"] for row in rows),
        "decisions_with_hints": sum(len({r["visible_from"] for r in c["rows"]}) for c in checks),
        "next_by_hint": _counts(row["next"] for row in rows),
        "previews": sum(row["action"] == "preview" for row in rows),
        "with_earlier_match": sum(bool(row["earlier"]) for row in rows),
        "with_later_match": sum(any(r["same_preview"] for r in row["later"]) for row in rows),
        "with_immediate_match": sum(
            any(r["same_preview"] and r["turn"] == row["visible_from"] for r in row["later"]) for row in rows
        ),
        "with_repeat": sum(any(r["repeat"] for r in row["later"]) for row in rows),
        "with_repeated_error": sum(any(r["same_error"] for r in row["later"]) for row in rows),
        "later_links": len(links),
        "later_calls": sum(c["later_calls"] for c in checks),
        "shared_calls": sum(len(c["shared_calls"]) for c in checks),
        "matching_calls": len({(n, r["call"]) for n, r in links if r["same_preview"]}),
        "repeat_calls": len({(n, r["call"]) for n, r in links if r["repeat"]}),
        "evidence_state": _counts(r["evidence_state"] for r in rows),
        "evidence_links": _counts(r["evidence"] for _, r in evidence),
        "evidence_calls": len({(n, r["call"]) for n, r in evidence}),
    }


def _targets(raw, check):
    """One entry per linked, nonempty reply, even when multiple hints precede it."""
    view = service_targets.inspect(raw, with_members=True)
    found = {row["call"]: row for row in view["rows"]}
    sources = defaultdict(list)
    for source in check["rows"]:
        for link in source["later"]:
            if link["evidence"] not in ("endpoint_fields", "endpoint_partial"):
                continue
            target = found.get(link["call"])
            if (
                not target
                or source["visible_from"] > target["turn"]
                or any(target[key] != link[key] for key in ("turn", "visible_from"))
            ):
                raise ValueError("unverified endpoint follow-up")
            sources[link["call"]].append({"call": source["call"], "evidence": link["evidence"]})
    rows = [
        {**row, "sources": sorted(sources[row["call"]], key=lambda entry: entry["call"])}
        for row in view["rows"]
        if row["call"] in sources
    ]
    return {"state": view["state"], "rows": rows}


def _target_summary(checks, views):
    result = service_targets.cohort(views)
    pages = [row for view in views.values() for row in view["rows"]]
    hints = [row for check in checks for row in check["rows"] if row["code"] in ("jq_index", "jq_iterate")]
    result["summary"].update(
        endpoint_hints=len(hints),
        with_eligible_followup=sum(
            any(link["evidence"] in ("endpoint_fields", "endpoint_partial") for link in row["later"])
            for row in hints
        ),
        links=sum(len(page["sources"]) for page in pages),
        shared_replies=sum(len(page["sources"]) > 1 for page in pages),
        assessed_pages=sum(page["page_counts"] is not None for page in pages),
        pages_with_evidence={
            key: sum(bool(page["page_counts"] and page["page_counts"][key]) for page in pages)
            for key in ("address_entries", "slices_with_ports", "ready_addressed", "joint_ready")
        },
        pages_with_mapping=sum(
            any(group["mapping"] == "verified" for group in page["items"]) for page in pages
        ),
    )
    return result


def _after_recurrence(checks, views):
    """Only count each later reply once per investigation, regardless of shared links."""
    replies = set()
    states = Counter()
    with_later = 0
    for n, (check, view) in enumerate(zip(checks, views, strict=True)):
        by_call = {row["call"]: row for row in check["rows"]}
        for result in view["rows"]:
            if result["source"] is None:
                continue
            row = by_call[result["call"]]
            states[row["evidence_state"]] += 1
            linked = [link["call"] for link in row["later"] if link["evidence"] != "none"]
            with_later += bool(linked)
            replies.update((n, call) for call in linked)
    return {
        "evidence_state": dict(sorted(states.items())),
        "with_linked_reply": with_later,
        "distinct_replies": len(replies),
    }


def report(*, archive=None, simulate=None, with_targets=False, mode=coach_feedback.MODE, recurrence=False,
           endpoint_recurrence=False):
    recurrence = recurrence or endpoint_recurrence
    if mode not in coach_feedback.MODES:
        raise ValueError("unknown coach policy")
    if (archive is None) == (simulate is None):
        raise ValueError("choose one feedback source")
    if simulate is not None:
        from scripts import coach_history_repro, log_arguments_repro

        result_type = log_arguments_repro.load(simulate).result_type
        archive = trajectory_cost.DEFAULT
    paths = trajectory_cost.sources(archive)
    if simulate is not None and tuple(path.name for path in paths) != trajectory_cost.FILES:
        raise ValueError("incomplete reference cohort")
    checks, targets, recurrence_views, endpoint_views = [], {}, [], []
    for path in paths:
        raw = holmes_io.read_response(path)
        if simulate is not None:
            raw, _ = coach_history_repro.audit(raw, result_type, mode=mode)
        check = {"run": path.stem, **coach_followup.audit(raw, mode=mode)}
        checks.append(check)
        if recurrence:
            recurrence_views.append({"run": path.stem, **coach_recurrence._verified(raw, check)})
        if endpoint_recurrence:
            view = coach_endpoint_recurrence._verified(raw, recurrence_views[-1])
            endpoint_views.append({"run": path.stem, **view})
        if with_targets:
            targets[path.stem] = _targets(raw, check)
    result = {
        "version": 1,
        "mode": mode,
        "source": "simulated_headers_unchanged_actions" if simulate is not None else "archive",
        "summary": summarize(checks),
        "checks": checks,
    }
    if with_targets:
        result["service_targets"] = _target_summary(checks, targets)
    if recurrence:
        result["recurrence"] = {
            "summary": coach_recurrence.summarize(recurrence_views),
            "later": _after_recurrence(checks, recurrence_views),
            "checks": recurrence_views,
        }
    if endpoint_recurrence:
        result["endpoint_recurrence"] = {
            "summary": coach_endpoint_recurrence.summarize(endpoint_views),
            "checks": endpoint_views,
        }
    return result


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--archive", type=Path, help="one verified FL answer or the complete FL pilot directory"
    )
    source.add_argument(
        "--simulate", type=Path, help="local pinned Holmes source, unchanged historical actions"
    )
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--service-targets", action="store_true", help="check ready targets on linked replies")
    cli.add_argument("--query-arguments", action="store_true", help="select tool-errors-v2 including query values")
    cli.add_argument("--recurrence", action="store_true", help="link recurring mistakes across visible turns")
    cli.add_argument("--endpoint-recurrence", action="store_true",
                     help="check EndpointSlice error locations and pre-dispatch offers, implies --recurrence")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose an unused output file")
    try:
        mode = coach_feedback.ARGUMENT_MODE if args.query_arguments else coach_feedback.MODE
        result = report(archive=args.archive, simulate=args.simulate, with_targets=args.service_targets,
                        mode=mode, recurrence=args.recurrence, endpoint_recurrence=args.endpoint_recurrence)
        payload = json.dumps(result, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(payload)
    except Exception:  # noqa: BLE001 - never show local paths, archived messages or query errors
        cli.exit(2, "Cannot verify this coach history or write the comparison.\n")
    console = {"source": result["source"], **result["summary"]}
    if args.query_arguments:
        console["mode"] = mode
    if args.service_targets:
        console["service_targets"] = result["service_targets"]["summary"]
    if args.endpoint_recurrence:
        console["endpoint_recurrence"] = result["endpoint_recurrence"]["summary"]
    if args.recurrence or args.endpoint_recurrence:
        console["recurrence"] = result["recurrence"]["summary"]
        console["after_recurrence"] = result["recurrence"]["later"]
    print(json.dumps(console))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
