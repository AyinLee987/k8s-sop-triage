"""Measure applicability to the original FL learning reports, without inventing an adoption.

Count format, claim wording, visible HTTP completions and isolated quote
opportunities separately. A shared status token does not tie a report to a log.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_correction_audit, trajectory_cost
from triage import (
    cart_request_review,
    decision_format,
    dispatch_review,
    grading_feedback,
    holmes_io,
    population_ranks,
    tool_coach,
    trajectory,
    visible_claims,
    visible_failures,
)

_COUNT = re.compile(
    r"(?<![0-9.])[0-9]{1,8}\s*(?:个|笔|次|条)\s*(?:HTTP\s*)?500(?![.0-9a-z])", re.IGNORECASE | re.ASCII
)
_LOG = re.compile(r"日志|\blogs?\b", re.IGNORECASE | re.ASCII)
_REQUIRE = log_correction_audit._require


def _wording(report):
    counts = Counter()
    for item in report.get("not_causes", []):
        why = item.get("why")
        direct = bool(visible_claims.frontend_target(item["object"]))
        counts["exclusions"] += 1
        counts["mentions_frontend"] += "frontend" in trajectory.services(item["object"])
        counts["direct_frontend"] += direct
        counts["direct_mentions_logs"] += direct and isinstance(why, str) and bool(_LOG.search(why))
        denial = visible_claims.denial(why)
        is_http = bool(denial and denial["measure"] in ("http_500", "http_5xx"))
        counts["http_denials_any_object"] += is_http
        counts["http_denials_direct_frontend"] += direct and is_http
    for item in report["root_causes"]:
        if item.get("role") != "primary":
            continue
        counts["primary"] += 1
        evidence = item.get("evidence")
        texts = [item.get("cause"), item.get("explains"), *(evidence if isinstance(evidence, list) else [])]
        # A lexical lead only. A mentioned count may be zero, hypothetical or from monitoring.
        counts["primary_count_mentions"] += any(isinstance(t, str) and _COUNT.search(t) for t in texts)
    return counts


def _inspect(raw):
    _REQUIRE(not grading_feedback.FIELDS.intersection(raw))
    _REQUIRE(type(raw.get("num_compactions", 0)) is int and not raw.get("num_compactions"))
    messages = holmes_io.evidence_history(raw)
    _REQUIRE(messages and holmes_io.terminal_problem(raw, raw.get("result")) is None)
    dispatch_review._inventory(messages)
    prefix = Counter()
    log_correction_audit._freeze(messages, prefix)
    pending = messages[-1]
    if "token_count" in pending:
        _REQUIRE(type(pending["token_count"]) is int and pending["token_count"] >= 0)
        pending = {k: v for k, v in pending.items() if k != "token_count"}
    fmt = decision_format.inspect(pending)
    _REQUIRE(fmt and fmt["framing"] in ("bare", "fenced", "multiple", "other", "broken"))
    report = trajectory.parse_report(raw)
    _REQUIRE(bool(report) == fmt["readable"])
    counts = _wording(report) if report else Counter()
    pages, facts, conflicts = cart_request_review._read_pages(
        tool_coach._arrivals(messages[:-1], latest_only=False), fill_log_default=True
    )
    seen = any(
        obs.status == 500
        for _, page, _ in pages
        for obs in visible_failures._observations(page, facts, conflicts)
    )
    # Different windows and populations. Never subtract the two counts or label a contradiction.
    monitor = population_ranks.checked_counts({"messages": messages})
    strict = fmt["v4_filter"] is True
    text_match = bool(counts["http_denials_direct_frontend"])
    wire_candidate = bool(prefix["with_candidate"])
    flags = Counter(
        runs=1,
        readable=int(bool(report)),
        strict_v4=int(strict),
        bare_strict_v4=int(strict and fmt["framing"] == "bare"),
        visible_http_500=int(seen),
        readable_visible_http_500=int(bool(report) and seen),
        matching_wording=int(text_match),
        wire_candidate=int(wire_candidate),
        candidate_and_wording=int(wire_candidate and text_match),
        visible_and_wording=int(seen and text_match),
        checked_monitor=int(bool(monitor)),
        visible_and_zero_monitor=int(bool(seen and monitor and monitor["http_5xx"] == 0)),
        visible_and_no_checked_monitor=int(seen and not monitor),
        visible_and_positive_monitor=int(bool(seen and monitor and monitor["http_5xx"] > 0)),
    )
    return flags, counts, fmt["framing"]


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _REQUIRE(tuple(p.name for p in paths) == trajectory_cost.FILES)
    runs, rows, framing = Counter(), Counter(), Counter()
    for path in paths:
        flags, counts, style = _inspect(holmes_io.read_response(path))
        runs.update(flags)
        rows.update(counts)
        framing[style] += 1
    _REQUIRE(runs["runs"] == sum(framing.values()) == len(paths))
    _REQUIRE(
        runs["visible_http_500"]
        == sum(
            runs["visible_and_" + group] for group in ("positive_monitor", "zero_monitor", "no_checked_monitor")
        )
    )
    return {"version": 1, "historical_edits_executed": 0, "runs": runs, "rows": rows, "framing": framing}


def main():
    try:
        result = audit()
    except Exception:  # noqa: BLE001 - no private paths or historical responses in diagnostics
        raise SystemExit("Could not verify log claim coverage.") from None
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
