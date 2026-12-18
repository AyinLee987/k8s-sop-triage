"""Freeze pending checks before independently verifying the archived log replies.

Run with python -B -I -S tests/log_exclusion_retries.py. All coordinates start
at one within a trace. Request differences are knowable before dispatch, but
executed window overlap needs both replies. Neither establishes a shared input,
the content of excluded lines or the effect of following an advisory.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_null_followups as peers

from triage import (
    decision_review,
    holmes_io,
    log_retry,
    log_stages,
    log_time,
    query_review,
)

handoff = peers.handoff
audit = handoff.audit
_require = peers._require


def _freeze(messages):
    """Observe every assistant batch before its first reply. Never pass saved calls."""
    history = audit._tool_record(messages, ())["messages"]
    frozen = {}
    turn = 0
    for i, message in enumerate(history[:-1]):
        if message["role"] != "assistant":
            continue
        turn += 1
        batch = message["tool_calls"]
        result = decision_review.review(history[: i + 1])
        _require(
            result["state"] == "tools"
            and result["turn"] == turn
            and result["requests"] == len(batch)
        )
        existing = {r["issued"] for r in result["notices"]}
        checks = {}
        if "exclusion_check" in result:
            notices = result["exclusion_check"]
            _require(isinstance(notices, list) and notices)
            for r in notices:
                _require(
                    all(
                        type(r[k]) is int
                        for k in ("issued", "prior", "position", "matched", "excluded")
                    )
                )
                n = r["issued"]
                _require(
                    1 <= r["position"] <= len(batch)
                    and n == len(frozen) + r["position"]
                    and n not in existing
                    and n not in checks
                    and r["prior"] in frozen
                    and 0 < r["excluded"] <= r["matched"]
                    and isinstance(r["advice"], str)
                    and r["advice"].strip()
                )
                checks[n] = r["prior"], r["matched"], r["excluded"]
        for position, request in enumerate(batch, 1):
            n = len(frozen) + 1
            fn = request["function"]
            log = fn["name"] == log_retry.TOOL
            params = query_review._object(fn["arguments"]) if log else None
            literal = bool(params and params.get("exclude_filter") == "null")
            _require(not literal or log_stages._request_service(params))
            _require(n not in checks or literal)
            frozen[n] = {
                "turn": turn,
                "position": position,
                "log": log,
                "params": params if literal else None,
                "other": n in existing,
                "check": checks.get(n),
            }
    return frozen


def _changes(before, after):
    """A changed wire field can still describe two inactive include filters."""

    def lookback(p):
        s = p["start_time"]
        _require(isinstance(s, str) and re.fullmatch(r"-[1-9][0-9]{0,4}", s))
        return -int(s)

    def direction(a, b):
        return "same" if a == b else "lower" if a > b else "higher"

    _require(
        before["end_time"] is None
        and (
            after["end_time"] is None
            or log_time.timestamp_ns(after["end_time"]) is not None
        )
        and all(type(p["limit"]) is int for p in (before, after))
    )
    fields = [
        k
        for k in ("start_time", "end_time", "filter", "limit")
        if before[k] != after[k]
    ]
    include = (
        "same"
        if "filter" not in fields
        else "both_inactive"
        if not before["filter"] and not after["filter"]
        else "changed"
    )
    return {
        "changed_fields": fields,
        "include": include,
        "lookback": direction(lookback(before), lookback(after)),
        "end": "moving" if after["end_time"] is None else "absolute",
        "limit": direction(before["limit"], after["limit"]),
    }


def _receipt(row, saved, calls):
    call = calls[row["call"] - 1]
    _require(holmes_io._same_json(saved["params"], call["result"]["params"]))
    window, _ = peers._page(row, call)
    return window, {
        "issued": row["issued"],
        "returned": row["returned"],
        "archive": row["call"],
        "turn": row["turn"],
        "position": saved["position"],
        "matched": row["total"] - row["losses"]["include"],
        "excluded": row["losses"]["exclude"],
        "shown": row["shown"],
        "closed": window[2],
    }


def _trace(messages, calls):
    frozen = _freeze(messages)
    pages = {p["issued"]: p for p in handoff._trace(messages, calls)}
    _require(pages.keys() == {n for n, v in frozen.items() if v["log"]})
    counts = Counter(
        batches=max(v["turn"] for v in frozen.values()),
        requests=len(frozen),
        logs=len(pages),
        other_requests_checked=sum(v["params"] is None for v in frozen.values()),
        other_requests_alerted=sum(
            v["params"] is None and bool(v["check"]) for v in frozen.values()
        ),
    )
    pairs = []
    for n, page in pages.items():
        pending = frozen[n]
        current = pending["params"]
        _require(page["turn"] == pending["turn"])
        if current is None:
            _require(not page.get("literal_exclude"))
            continue
        counts["literal"] += 1
        counts["other_notice"] += pending["other"]
        if page.get("literal_exclude"):
            counts["verified"] += 1
            counts["removed" if page["losses"]["exclude"] else "zero_removed"] += 1
        else:
            _require(page["state"] == "error")
            counts["errors"] += 1

        # Compare with a broad independent baseline for these fixed records.
        # A matching empty page alone is not a general rule for eligibility.
        priors = [
            i
            for i, old in pages.items()
            if old["visible_from"] <= pending["turn"]
            and old["state"] == "empty"
            and old.get("literal_exclude")
            and old["losses"]["exclude"]
            and all(
                frozen[i]["params"][k] == current[k] for k in ("namespace", "pod_name")
            )
        ]
        counts["with_prior_empty"] += bool(priors)
        check = pending["check"]
        _require(bool(check) == (bool(priors) and not pending["other"]))
        if not check:
            continue
        prior, matched, excluded = check
        _require(prior in priors)
        first, source = _receipt(pages[prior], frozen[prior], calls)
        _require(source["matched"] == matched and source["excluded"] == excluded)
        last, retry = _receipt(page, pending, calls)
        counts["checks"] += 1
        counts["again_removed_empty"] += bool(
            retry["excluded"] and page["state"] == "empty"
        )
        counts["immediately_previous"] += source["turn"] + 1 == retry["turn"]
        pairs.append(
            {
                "prior": source,
                "retry": retry,
                "before_dispatch": _changes(frozen[prior]["params"], current),
                "after_reply": {
                    "overlap": max(first[0], last[0]) <= min(first[1], last[1]),
                    "shorter": last[1] - last[0] < first[1] - first[0],
                    "later_start": last[0] > first[0],
                    "later_end": last[1] > first[1],
                },
            }
        )
    return counts, pairs


def _controls(messages, source, retry):
    """Perturb only after freezing and validating the original decisions."""
    history = audit._tool_record(messages, ())["messages"]
    starts = [i for i, m in enumerate(history) if m["role"] == "assistant"]
    begin, following = starts[source["turn"] - 1 : source["turn"] + 1]
    pending = starts[retry["turn"] - 1]
    prefix = history[: pending + 1]
    replies = [i for i, m in enumerate(history) if m["role"] == "tool"]
    old, new = (replies[r["returned"] - 1] for r in (source, retry))
    _require(begin < old < following <= pending < new)
    earlier = max(
        i for i in replies if i < begin and history[i]["name"] == log_retry.TOOL
    )
    totals = Counter()

    def no_check(variant, label):
        note = decision_review.review(variant)
        _require(
            note["state"] == "tools"
            and "exclusion_check" not in note
            and all(r["position"] != retry["position"] for r in note["notices"])
        )
        totals[label] += 1

    no_check(prefix[:begin] + prefix[following:], "no_check_without_prior_batch")
    incomplete = decision_review.review(prefix[:old] + prefix[old + 1 :])
    _require(incomplete["state"] == "invalid" and "exclusion_check" not in incomplete)
    totals["invalid_without_prior_reply"] += 1
    # Keep the original envelope and put a different reply's content in it.
    # The retry's actual content is a deliberately impossible future control.
    for label, index in (
        ("no_check_earlier_content", earlier),
        ("no_check_retry_content", new),
    ):
        _require(history[index]["content"] != history[old]["content"])
        replacement = {**history[old], "content": history[index]["content"]}
        no_check([*prefix[:old], replacement, *prefix[old + 1 :]], label)
    return totals


def run():
    groups = {
        "pilots": (audit.pilots._tools(raw) for _, raw in audit.pilots._verified()),
        "learning_and_incident": audit.archive._records(),
    }
    counts, controls, affected = Counter(), Counter(), []
    for group, records in groups.items():
        for n, (messages, calls) in enumerate(records, 1):
            totals, pairs = _trace(messages, calls)
            counts.update(totals)
            counts["traces"] += 1
            for pair in pairs:
                controls.update(_controls(messages, pair["prior"], pair["retry"]))
            if pairs:
                affected.append({"source": group, "trace": n, "pairs": pairs})
    _require(
        counts["traces"] == 63 and counts["logs"] == 1387 and counts["literal"] == 211
    )
    _require(counts["requests"] == counts["literal"] + counts["other_requests_checked"])
    _require(counts["checks"] == counts["again_removed_empty"] == 3)
    return {
        "version": 1,
        "model_calls": 0,
        "counts": counts,
        "controls": controls,
        "affected": affected,
    }


if __name__ == "__main__":
    try:
        _require(len(sys.argv) == 1)
        print(json.dumps(run(), sort_keys=True))
    except (OSError, ArithmeticError, *audit.pilots._INVALID):
        sys.exit("Could not verify the tool-only retry checks.")
