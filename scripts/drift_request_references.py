"""Estimate the reach of request-ID checks. No assertion of monitoring membership."""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_request_links, drift_revision_mentions, redecision
from triage import (
    cart_request_review,
    decision_drift,
    decision_format,
    decision_review,
    dispatch_review,
    monitor_log_scope,
    tool_coach,
    trajectory,
)
from triage import visible_failures as vf
from triage.redecision import require

_TOKEN = re.compile(r"[A-Za-z0-9_-]+")
_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def _tokens(text):
    return {v for v in _TOKEN.findall(text) if 8 <= len(v) <= 128}


def _values(item):
    if isinstance(item, str):
        yield item
    elif isinstance(item, dict):
        for v in item.values():
            yield from _values(v)
    elif isinstance(item, list):
        for v in item:
            yield from _values(v)


def _abbreviated(ids, tokens):
    """Only unambiguous leading fragments among these visible IDs; never join across runs."""
    matches = set()
    for token in tokens - ids:
        candidates = [key for key in ids if key.startswith(token)]
        if len(candidates) == 1:
            matches.add(candidates[0])
    return matches


def _index(arrivals, strict, *, sources=None):
    pages, facts, conflicts = cart_request_review._read_pages(
        arrivals, fill_log_default=not strict, verify_rows=strict
    )
    groups = {"complete": set(), "5xx": set(), "checkout_500": set()}
    for pos, page, _ in pages:
        by_line = {v[vf._DONE]: k for k, v in page.items() if vf._DONE in v}
        for event in vf._observations(page, facts, conflicts):
            key = by_line[event.completion_line]
            groups["complete"].add(key)
            if 500 <= event.status < 600:
                groups["5xx"].add(key)
            if (event.method, event.path, event.status) == ("POST", "/cart/checkout", 500):
                groups["checkout_500"].add(key)
                if sources is not None:
                    sources.setdefault(
                        key,
                        {
                            "issued": pos["issued"],
                            "visible_from": pos["visible_from"],
                            "completion_line": event.completion_line,
                        },
                    )
    return groups


def counts(history, *, strict):
    decision_drift._prefix(history, False)
    prefix, answer = history[:-1], history[-1]
    dispatch_review._inventory(prefix, complete=True)
    require(answer["role"] == "assistant" and not answer.get("tool_calls") and type(answer["content"]) is str)
    summary = monitor_log_scope._summary(prefix)
    text = answer["content"]
    parsed = trajectory.parse_report({"result": text})
    raw = _tokens(text)
    fields = {v for s in _values(parsed) for v in _tokens(s)}
    groups = _index(tool_coach._arrivals(prefix, latest_only=False), strict)
    ids = groups["complete"]
    refs = {
        "raw": raw,
        "fields": fields,
        "either": raw | fields,
        "prefix": _abbreviated(ids, raw | fields),
    }
    out = Counter(
        investigations=1,
        summary=int(bool(summary)),
        parsed=int(bool(parsed)),
        uuid_shaped=int(any(_UUID.fullmatch(token) for token in raw | fields)),
        long_token=int(bool(raw)),
    )
    haystack = "\n".join([text, *_values(parsed)]).lower()
    for group, keys in groups.items():
        eligible = {k for k in keys if len(k) >= 8}
        broad, fragment = drift_request_links._contains(haystack, {k.lower() for k in eligible})
        out[group + "_broad_runs"] = int(broad)
        out[group + "_fragment_runs"] = int(fragment)
        out[group + "_ids"] = len(keys)
        out[group + "_long_ids"] = len(eligible)
        out[group + "_uuid_ids"] = sum(bool(_UUID.fullmatch(k)) for k in keys)
        out[group + "_runs"] = int(bool(keys))
        out[group + "_with_summary"] = int(bool(eligible and summary))
        for label, tokens in refs.items():
            hits = eligible & tokens
            out[group + "_" + label + "_ids"] = len(hits)
            out[group + "_" + label + "_runs"] = int(bool(hits))
    return out


def _positions(history):
    """Identify candidate fields only; a denial and a positive mention count alike."""
    decision_drift._prefix(history, False)
    prefix, pending = history[:-1], decision_review._unsigned_message(history[-1])
    turn, _ = dispatch_review._inventory(prefix, complete=True)
    fmt = decision_format.inspect(pending)
    require(fmt)
    if not fmt["scope_supported"]:
        return None
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    ids = _index(arrivals, False)["complete"]
    strict = {}
    _index(arrivals, True, sources=strict)
    positions = []
    for path, n, line in drift_revision_mentions._lines(pending["content"], fmt, pending):
        if path in ("before", "after"):
            continue
        tokens = _tokens(line)
        for key in sorted(
            (tokens & ids | _abbreviated(ids, tokens)) & strict.keys(),
            key=lambda k: (strict[k]["issued"], strict[k]["completion_line"]),
        ):
            positions.append(
                {
                    "answer_turn": turn + 1,
                    "field": path,
                    "line": n,
                    "reference": "full" if key in tokens else "unique_visible_prefix",
                    **strict[key],
                }
            )
    return positions


def main():
    result = {
        "verified_rows": Counter(),
        "ordinary_pages": Counter(),
        "readable_fields": 0,
        "checkout_positions": [],
    }
    for number, (_, hist, _) in enumerate(redecision.histories(), 1):
        result["ordinary_pages"].update(counts(hist, strict=False))
        result["verified_rows"].update(counts(hist, strict=True))
        if (rows := _positions(hist)) is not None:
            result["readable_fields"] += 1
            result["checkout_positions"].extend({"investigation": number, **r} for r in rows)
    require(result["verified_rows"]["investigations"] == 24)
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001 - never print an investigation
        sys.exit("Unable to verify the fixed request reference cohort.")
