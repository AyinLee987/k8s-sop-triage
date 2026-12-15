"""Perturb one visible frontend card refusal at a time in the FL learning cohort.

Pages are fragments, not recorded monitor polls. Only counts and source
coordinates can leave this replay. No request identifiers or raw logs.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from pathlib import Path

from scripts import trajectory_cost
from triage import card_refusal, remediate
from triage.frontend_failures import visible_log_pages
from triage.holmes_io import parse_object, read_response
from triage.log_pages import validated_pages
from triage.traffic_scope import recorded_scope
from triage.trajectory import observation_events

_ID = "http.req.id"
_PATH = "http.req.path"
_METHOD = "http.req.method"


def _prior(rows, events):
    """ID-only part of the previous rule, restricted to isolated checkout pairs."""
    ids = {
        r[_ID]
        for r in events
        if r.get("message") == "request error"
        and r.get(_PATH) == remediate.CHECKOUT
        and isinstance(r.get("error"), str)
        and re.search(r"\bcannot process [a-zA-Z0-9_-]+ credit cards\b", r["error"])
    }
    return sum(r.status == 500 and r.path == remediate.CHECKOUT and r.request_id in ids for r in rows)


def _compare(events):
    body = "\n".join(map(json.dumps, events))
    rows, n, legacy, _, invalid, _ = remediate._window(body)
    if legacy or invalid or len(rows) != 1:
        raise ValueError("unusable pair")
    return _prior(rows, events), n


def _trials(error, done):
    # Keep the completion and ID fixed. Change only the indicated field,
    # add one conflicting line, or change ordering/multiplicity as controls.
    return {
        "original": [error, done],
        "reordered": [done, error],
        "duplicate": [error, done, error],
        "session": [{**error, "session": str(error.get("session", "")) + "-other"}, done],
        "method": [{**error, _METHOD: "GET"}, done],
        "time": [{**error, "timestamp": "1970-01-01T00:00:00Z"}, done],
        "quoted": [{**error, "error": "unavailable. cached response: " + error["error"]}, done],
        "conflict": [error, done, {**error, "error": "rpc Unavailable"}],
    }


def _page(lines, coordinates, counts):
    rows, expected, legacy, _, invalid, _ = remediate._window("\n".join(lines))
    if invalid or legacy:
        counts["unusable_pages"] += 1
        return []
    counts["user_completion_occurrences"] += len(rows)
    counts["checkout_500_occurrences"] += sum(r.path == remediate.CHECKOUT and r.status == 500 for r in rows)
    keyed = {}
    for i, line in enumerate(lines, 1):
        try:
            item = parse_object(line)
        except (ValueError, RecursionError):
            continue
        key = item.get(_ID)
        if not isinstance(key, str) or not key:
            continue
        if item.get("message") in ("request error", "request complete"):
            keyed.setdefault(key, []).append((i, item))
    candidates = []
    for events in keyed.values():
        errors = [(i, r) for i, r in events if r["message"] == "request error"]
        done = [(i, r) for i, r in events if r["message"] == "request complete"]
        if len(errors) != 1 or not card_refusal.reason_matches(errors[0][1].get("error")):
            continue
        i, error = errors[0]
        if not done:
            candidates.append(({**coordinates, "error_line": i, "completion_line": None}, None))
        elif len(done) == 1 and _compare([error, done[0][1]]) == (1, 1):
            candidates.append(
                (
                    {**coordinates, "error_line": i, "completion_line": done[0][0]},
                    _trials(error, done[0][1]),
                )
            )
    # A complex or ambiguous page cannot authorize an isolated-pair experiment.
    if sum(trials is not None for _, trials in candidates) != expected:
        counts["ambiguous_pages"] += 1
        return []
    return candidates


def audit(records):
    counts = Counter(
        dict.fromkeys(
            (
                "runs",
                "visible_pages",
                "validated_pages",
                "unusable_pages",
                "ambiguous_pages",
                "user_completion_occurrences",
                "checkout_500_occurrences",
                "paired",
                "error_only",
            ),
            0,
        )
    )
    locations, outcomes = [], {}
    for name, record in records:
        if name + ".json" not in trajectory_cost.FILES or recorded_scope(record) is not None:
            raise ValueError("expected original FL data")
        params = {}
        events = observation_events(record, log_args=params)
        if events is None:
            raise ValueError("unverified trace")
        counts["runs"] += 1
        counts["visible_pages"] += sum(1 for _ in visible_log_pages(record, events, ("frontend",)))
        for event, body, _, _ in validated_pages(record, events, params, ("frontend",)):
            counts["validated_pages"] += 1
            call = event["call"]
            prefix = params[call]["pod_name"] + "/server: "
            lines = [s.removeprefix(prefix) for s in body.splitlines()]
            location = {"run": name, "call": call, "visible_from": event["visible_from"]}
            for ref, trials in _page(lines, location, counts):
                locations.append(ref)
                if trials is None:
                    counts["error_only"] += 1
                    continue
                counts["paired"] += 1
                for kind, variant in trials.items():
                    previous, current = _compare(variant)
                    row = outcomes.setdefault(kind, {"trials": 0, "id_only": 0, "current": 0})
                    row["trials"] += 1
                    row["id_only"] += previous
                    row["current"] += current
    return {
        "unit": "visible_page_occurrences_not_monitor_samples",
        "counts": dict(counts),
        "locations": locations,
        "discounted": outcomes,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        report = audit((p.stem, read_response(p)) for p in trajectory_cost.sources(trajectory_cost.DEFAULT))
        text = json.dumps(report, indent=2) + "\n"
        if args.out is None:
            print(text, end="")
        else:
            with args.out.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        parser.exit(2, "Could not verify FL frontend refusal examples or save output.\n")


if __name__ == "__main__":
    main()
