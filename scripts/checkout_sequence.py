"""Conditional window check for the ten stated checkout durations in FL05-r1.

Run with python -B -I -S scripts/checkout_sequence.py. Only aggregate differences
are exported. Time is application log time. No collection start is assumed.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections import Counter
from itertools import combinations_with_replacement
from pathlib import Path
from statistics import median

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_review as archive
from scripts.scope_claim_timeline import _SELECTED
from triage import (
    dispatch_review,
    monitor_log_scope,
    population_ranks,
    query_review,
    request_sample,
    tool_coach,
)

_NS = 10**9
_require = dispatch_review._require


def bounds(events, wanted, left, right, slack):
    """Each event can move independently. Allow either choice at an endpoint."""
    possible, mandatory = Counter(), Counter()
    for t, value in events:
        if left - slack <= t <= right + slack:
            possible[value] += 1
        if left + slack < t < right - slack:
            mandatory[value] += 1
    # Separate minima, not two estimates of the same error. In each bin we
    # may choose any number of optional matches without changing other bins.
    return (mandatory - wanted).total(), (wanted - possible).total()


def free(events, wanted):
    """Trim an interval to the earliest and latest selected event times."""
    stamps = sorted({t for t, _ in events})
    choices = []
    for left, right in combinations_with_replacement(stamps, 2):
        skip, missing = bounds(events, wanted, left, right, 0)
        if not missing:
            choices.append((right - left, skip))
    return {
        "span_ns": min((size for size, _ in choices), default=None),
        "skip": min((skip for _, skip in choices), default=None),
    }


def fixed(events, wanted, width, slack):
    """Sweep every change of eligibility or obligation, including exact ties."""
    _require(type(width) is int and width > 0 and type(slack) is int and slack >= 0)
    # At a boundary the observed row is optional. Include the adjacent
    # nanoseconds as well to represent every intervening open interval.
    starts = {
        t + shift + sign * slack + neighbor
        for t, _ in events
        for shift in (-width, 0)
        for sign in (-1, 1)
        for neighbor in (-1, 0, 1)
    }
    values = [bounds(events, wanted, s, s + width, slack) for s in starts or {0}]
    return {
        "skip_if_visible": min(
            (skip for skip, missing in values if not missing), default=None
        ),
        "unseen_if_no_skip": min(missing for skip, missing in values if not skip),
        # Exploratory joint relaxation, separate from the two frozen checks.
        "unseen_if_at_most_one_skip": min(
            missing for skip, missing in values if skip <= 1
        ),
    }


def _checkouts(arrivals):
    rows = {}
    for pos, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        if item and item.path == "/cart/checkout":
            _require(item.method == "POST" and type(row["http.resp.took_ms"]) is int)
            key = row["http.req.id"]
            _require(key not in rows)
            rows[key] = (pos["issued"], item.end, (item.status, int(item.ms)))
    return rows


def _summary(rows, wanted, width):
    events = [(t, value) for _, t, value in rows.values()]
    return {
        "observed": len(events),
        "failed": sum(v[0] == 500 for _, v in events),
        "free": free(events, wanted),
        "fixed": {s: fixed(events, wanted, width, s * _NS) for s in (0, 1, 5, 30)},
    }


def audit():
    ((key, messages),) = archive._inputs(Namespace(run="FL05-r1", stdin=False))
    turn = sum(m["role"] == "assistant" for m in messages)
    _require((key, turn) == ("FL05-r1", 17))
    claim = _SELECTED[key, turn]
    durations = [ms for group, ms in claim if group == "order_5xx"]
    prefix, answer = messages[:-1], messages[-1]
    _require(answer["role"] == "assistant" and not answer.get("tool_calls"))
    _require(
        len(durations) == len(claim) == 10
        and answer["content"].count("/".join(map(str, durations)) + "ms") == 1
    )
    stats = monitor_log_scope._summary(prefix)
    ranks = population_ranks.read({"messages": prefix})
    _require(
        stats["seconds"] == 165
        and stats["orders"] == stats["failed"] == stats["http_5xx"] == 10
        and stats["slow"] == 0
        and median(durations) == ranks["checkout_p50_ms"] == 10
    )
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    rows = _checkouts(arrivals)
    pages = sorted({issued for issued, _, _ in rows.values()})
    _require(pages == [10, 28] and len(rows) == 31)
    sources = set()
    for pos, req, _ in arrivals:
        if pos["issued"] in pages:
            params = query_review._object(req["function"]["arguments"])
            sources.add((params["namespace"], params["pod_name"]))
    _require(len(sources) == 1)
    early = [a for a in arrivals if a[0]["issued"] == pages[0]]
    _require(len(early) == 1 and early[0][0]["turn"] == 5)
    first = _checkouts(early)
    _require(first.items() <= rows.items() and len(first) == 28)
    wanted = Counter((500, ms) for ms in durations)
    width = stats["seconds"] * _NS
    return {
        "issued": pages,
        "first_page": _summary(first, wanted, width),
        "all": _summary(rows, wanted, width),
    }


if __name__ == "__main__":
    try:
        print(json.dumps(audit(), allow_nan=False))
    except (OSError, *dispatch_review._INVALID):
        sys.exit("Unable to verify the checkout sequence.")
