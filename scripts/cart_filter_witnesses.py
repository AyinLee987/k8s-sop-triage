"""Replay a proposed cart include condition on verified, earlier log pairs.

Measurement only. A split on two old lines does not establish the goal of
a later query or the presence of either line in the later source.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from scripts import redecision
from scripts.drift_receipt_continuity import _reverse_batches
from triage import (
    cart_gap_coach as gap,
)
from triage import (
    cart_request_review as review,
)
from triage import (
    cart_rpc_review,
    dispatch_review,
    drift_prompt,
    holmes_io,
    log_control,
    log_pages,
    log_preview,
    log_stages,
    log_time,
    query_review,
    tool_coach,
)
from triage import (
    visible_failures as vf,
)
from triage.redecision import require

_TOOL = "fetch_pod_logs"
_SCOPES = ("same", "other_window", "other_pod")
# Static constants only, never a supplied filter. Every field dot is
# deliberately a wildcard here, even for a narrower escaped-dot request.
_BROAD = {k: re.compile(k, re.IGNORECASE) for k in gap._ALLOWED}


def _could_match(text, parts):
    pos = 0
    for part in parts:
        match = _BROAD[part].search(text, pos)
        if not match:
            return False
        pos = match.end()
    return True


def _window(params):
    values = params["start_time"], params["end_time"]
    if all(log_time.timestamp_ns(t) is not None and t.endswith(("Z", "+00:00")) for t in values):
        return values
    return None


def _candidate(req):
    fn = req["function"]
    if fn["name"] != _TOOL:
        return None
    args = query_review._object(fn["arguments"])
    if (
        log_stages._scope(args) != "frontend"
        or not log_control._identified("boutique", args["pod_name"], "frontend")
        or args["exclude_filter"]
        or not (parts := gap._terms(args["filter"]))
    ):
        return None
    return args, parts


def _prior(history):
    arrivals = tool_coach._arrivals(history, latest_only=False)
    pages, facts, conflicts = review._read_pages(arrivals, verify_rows=True)
    sources = {pos["issued"]: (req, reply) for pos, req, reply in arrivals}
    for pos, page, _ in pages:
        pairs = [
            item
            for item in vf._observations(page, facts, conflicts)
            if cart_rpc_review._group(item)[0] == "caller"
        ]
        if not pairs:
            continue
        # Use the old bytes of this exact page, not a re-encoded shared fact.
        args, body, text, _ = review._page(*sources[pos["issued"]])
        _, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
        pod = args["pod_name"]
        lines = text.splitlines()
        for item in sorted(pairs, key=lambda o: o.completion_line):
            err = lines[item.error_line - 1].removeprefix(pod + "/server: ")
            done = lines[item.completion_line - 1].removeprefix(pod + "/server: ")
            begin, end = (
                log_time.timestamp_ns(holmes_io.parse_object(s).get("timestamp")) for s in (err, done)
            )
            if begin is None or end is None or not log_pages.times_fit(args, footer, begin, end):
                continue
            ref = {**pos, "error_line": item.error_line, "completion_line": item.completion_line}
            yield args, err, done, ref


def _find(prior, args, parts):
    hits = {}
    window = _window(args)
    for old, err, done, ref in prior:
        if not gap._matches(done, parts) or _could_match(err, parts):
            continue
        if old["pod_name"] != args["pod_name"]:
            scope = "other_pod"
        elif not window or _window(old) != window:
            scope = "other_window"
        else:
            scope = "same"
        hits.setdefault(scope, (ref, old))
    for key in _SCOPES:
        if key in hits:
            ref, old = hits[key]
            example = {"scope": key, "prior": ref}
            if key == "other_window":
                example["both_relative"] = all(str(p["start_time"]).startswith("-") for p in (old, args))
            return example
    return None


def measure(prefix):
    """Invoked at selection. No receipt from the selected batch is in the prefix."""
    turn, issued = dispatch_review._inventory(prefix)
    require(drift_prompt._clean(prefix) and drift_prompt._plain_replies(prefix))
    pending = prefix[-1]["tool_calls"]
    wanted = [(issued[req["id"]], picked) for req in pending if (picked := _candidate(req))]
    prior = list(_prior(prefix[:-1])) if wanted else []
    return [{"issued": n, "turn": turn, "example": _find(prior, *picked)} for n, picked in wanted]


def _read(history):
    eligible = {}
    after = set()
    counts = Counter()
    for i, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        if i and history[i - 1]["role"] == "tool":
            advice = gap.advise(history[:i])
            if advice:
                after.update(s["issued"] for s in advice["sources"] if s["reason"] == "completion")
        if not (batch := msg.get("tool_calls")):
            continue
        counts.update(batches=1, logs=sum(req["function"]["name"] == _TOOL for req in batch))
        for item in measure(history[: i + 1]):
            n = item["issued"]
            require(n not in eligible)
            eligible[n] = item
    return eligible, sorted(after), counts


def _summarize(eligible, after):
    counts = Counter(after=len(after), syntax=len(eligible))
    for n in after:
        if n not in eligible:
            counts["after_unsupported"] += 1
    for n, item in eligible.items():
        label = item["example"]["scope"] if item["example"] else "no_example"
        counts[label] += 1
        if n in after:
            counts["after_" + label] += 1
            if label == "other_window" and item["example"]["both_relative"]:
                counts["after_both_relative"] += 1
    return counts


def run():
    totals = Counter()
    for _, h, _ in redecision.histories():
        eligible, after, counts = _read(h)
        require((eligible, after, counts) == _read(_reverse_batches(h)))
        totals.update(counts)
        totals.update(_summarize(eligible, after))
        totals["investigations"] += 1
    require(totals["investigations"] == 24 and totals["batches"] == 451 and totals["after"] == 4)
    return totals


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - suppress archived inputs
        raise SystemExit("Could not verify paired log examples.") from None
