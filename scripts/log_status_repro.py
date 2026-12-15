"""Compare two pinned Holmes filters on synthetic single-container frontend logs.

The narrow target is JSON request completions with top-level status 500,
plus explicit error/warn records. Other 5xx, prose and plain text can still
matter. The field expression searches text, not JSON structure. Display
uses the latest lines in a closed whole-second window, before model clipping.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import log_window_repro as pinned
from triage.log_preview import split_output
from triage.log_status import STATUS_PATTERN

TARGET = ("http_500", "error", "warn")
FILTERS = {"bare": "error|warn|500", "field": "error|warn|" + STATUS_PATTERN}


@dataclass(frozen=True)
class Row:
    ms: int
    kind: str
    text: str


def _done(ms, kind, status=200, *, request=None, took=13, nested=False):
    payload = {
        "message": "request complete",
        "timestamp": pinned._at(ms),
        "session": "synthetic-session",
        "http.req.id": request or f"q-{ms:x}",
        "http.req.method": "GET",
        "http.req.path": "/cart",
        "http.resp.took_ms": took,
        "http.resp.status": status,
    }
    if nested:
        payload["downstream"] = {"http.resp.status": 500}
    if isinstance(status, str):
        payload["level"] = "info"
        return Row(ms, kind, json.dumps(payload, separators=(",", ":")))
    return Row(ms, kind, json.dumps(payload))


_NOISE = (
    _done(500, "timestamp"),
    _done(625, "request_id", request="q-15003"),
    _done(730, "duration", took=1500),
)
_WORDS = (
    Row(220, "error", '{"message":"request error","detail":"deadline exceeded"}'),
    Row(290, "warn", '{"level":"WARN","message":"retrying"}'),
)
_EARLY = (
    _done(-100, "http_500", 500),
    _done(80, "http_500", 500),
    _done(150, "http_500", "500"),
    *_WORDS,
    *_NOISE,
    _done(1100, "http_500", 500),
)
_NESTED = (
    _done(100, "http_500", 500),
    _done(210, "nested", nested=True),
    Row(300, "other_message", '{"message":"proxy response","http.resp.status":500}'),
)
# Legal JSON spelling for the same top-level key. This deliberately departs
# from the normal frontend serializer to expose a text matcher's limits.
_ESCAPED = _done(145, "http_500", 500).text.replace(
    "http.resp.status", r"http\u002eresp\u002estatus"
)
CASES = {
    "uncapped": (20, _EARLY),
    "numeric_tail": (4, _EARLY),
    "too_small": (2, _EARLY),
    "recent_status": (
        2,
        (*_NOISE, _done(800, "http_500", "500"), _done(950, "http_500", 500)),
    ),
    "nested_tail": (2, _NESTED),
    "escaped_key": (20, (Row(145, "http_500", _ESCAPED),)),
    "other_formats": (
        20,
        (
            Row(50, "upstream_text", '{"message":"upstream replied HTTP 500"}'),
            Row(130, "plain_text", "GET /cart HTTP/1.1 500 internal failure"),
            Row(190, "warn", "WARN checkout retry after upstream HTTP 500"),
            _done(280, "other_5xx", 502),
            _done(350, "other_5xx", 503, request="q-500a"),
            _done(420, "other_5xx", 504),
        ),
    ),
    "healthy": (20, (_done(40, "healthy"), *_NOISE)),
    "clean": (20, (_done(40, "healthy"),)),
}


def _counts(rows):
    return dict(Counter(r.kind for r in rows))


def _read(reply, rows, pattern, limit):
    """Verify actual displayed identities, both stages of filtering and the limit."""
    if reply.status not in ("success", "no_data") or not isinstance(reply.data, str):
        raise ValueError("query failed")
    body, footer = split_output(reply.data)
    by_text = {r.text: r for r in rows}
    text_hits = [r for r in rows if re.search(pattern, r.text, re.IGNORECASE)]
    eligible = [r for r in text_hits if 0 <= r.ms <= 1000]
    count = len(eligible)
    display = f"all {count} " + ("filtered " if count != len(rows) else "") + "logs"
    if count > limit:
        display = f"latest {limit} of {count} filtered logs ({count - limit} omitted)"
    if (
        len(by_text) != len(rows)
        or body.splitlines() != [r.text for r in eligible[-limit:]]
        or (reply.status == "success") != bool(eligible)
        or f"Total logs found before filtering: {len(rows)}" not in footer.splitlines()
        or f"Display: Showing {display}" not in footer.splitlines()
        or re.findall(r"Matched: (\d+) logs", footer) != [str(len(text_hits))]
    ):
        raise ValueError("unexpected pinned display or counts")
    shown = [by_text[line] for line in body.splitlines()]
    targets = [r for r in rows if 0 <= r.ms <= 1000 and r.kind in TARGET]
    hit = len(set(shown).intersection(targets))
    return shown, {
        "text_matches_before_time": len(text_hits),
        "in_window_before_limit": count,
        "shown": len(shown),
        "shown_by_kind": _counts(shown),
        "tp": hit,
        "fp": len(shown) - hit,
        "fn": len(targets) - hit,
        "recall": round(hit / len(targets), 4) if targets else None,
        "precision": round(hit / len(shown), 4) if shown else None,
    }


def run_case(api, limit, rows):
    lines = "\n".join(
        f"[frontend-synthetic/server] {pinned._at(r.ms)} {r.text}" for r in rows
    )

    def fake_fetch(_params, previous):
        return api._parse_kubectl_logs(None, "" if previous else lines)

    backend = SimpleNamespace(_fetch_kubectl_logs=fake_fetch)
    result = {
        "limit": limit,
        "in_window": _counts(r for r in rows if 0 <= r.ms <= 1000),
    }
    pages = {}
    for arm, pattern in FILTERS.items():
        params = api.FetchPodLogsParams(
            namespace="boutique",
            pod_name="frontend-synthetic",
            start_time=pinned._at(0),
            end_time=pinned._at(1000),
            limit=limit,
            filter=pattern,
        )
        reply = api.fetch_pod_logs(backend, params)
        pages[arm], result[arm] = _read(reply, rows, pattern, limit)
    # Compare line identities before grouping. Two lines of the same kind
    # might otherwise cancel in the display delta.
    result["added"] = _counts(r for r in pages["field"] if r not in pages["bare"])
    result["lost"] = _counts(r for r in pages["bare"] if r not in pages["field"])
    return result


def reproduce(source):
    api = pinned._load(source)
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "target": list(TARGET),
        "filters": FILTERS,
        "cases": {name: run_case(api, *inputs) for name, inputs in CASES.items()},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--source", type=Path, help="Root of the pinned local source")
    inputs.add_argument(
        "--installed", action="store_true", help="Use the pinned local installation"
    )
    args = parser.parse_args(argv)
    try:
        result = reproduce(pinned.installed_root() if args.installed else args.source)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(
            2,
            f"Reproduction incomplete ({type(exc).__name__}). Check pins, dependencies and displayed rows.\n",
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
