"""Verify business event counts under a literal null exclusion on synthetic pinned log calls."""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_delivery_repro as delivery
from scripts import log_window_repro as pinned
from triage import log_observer, log_preview

_POD = "recommendationservice-private"
_EVENT = "[Recv ListRecommendations] product_ids=['ABCDEF1234']"
_BASE = int(pinned.BASE.timestamp())
_CLOCK = SimpleNamespace(time=lambda: _BASE + 120)
_KEYS = ("excluded", "inside", "events", "visible_without_exclusion", "displaced")


def _require(ok):
    if not ok:
        raise ValueError("unexpected exclusion observation")


@dataclass(frozen=True)
class _Case:
    current: tuple[str, ...]
    previous: tuple[str, ...] = ()
    include: str | None = None
    exclude: str | None = "null"
    limit: int = 1
    fixed: bool = False


def _line(
    ms, *, message=_EVENT, task=None, source="pod/" + _POD + "/server", app_ms=None
):
    # Spell decimal application seconds directly. No float round-trip through the epoch.
    row = {
        "name": "recommendationservice-server",
        "message": message,
        "severity": "INFO",
        "taskName": task,
    }
    app = ms if app_ms is None else app_ms
    text = (
        json.dumps(row)[:-1]
        + f', "timestamp": {_BASE + app // 1000}.{app % 1000:03d}}}'
    )
    return f"[{source}] {pinned._at(ms)} {text}"


def _params(api, case, *_):
    # stages._Clock in the harness emits its footer at this same second.
    api.process_timestamps_to_int.__globals__["time"] = _CLOCK
    return api.FetchPodLogsParams(
        namespace="boutique",
        pod_name=_POD,
        start_time=pinned._at(60000) if case.fixed else "-60",
        end_time=pinned._at(120000) if case.fixed else None,
        filter=case.include,
        exclude_filter=case.exclude,
        limit=case.limit,
    )


def _without_exclusion(api, case):
    """Independent oracle on the same in-memory fixture. Never dispatch a second query."""
    rows = []
    for source in (case.previous, case.current):
        rows.extend(api._parse_kubectl_logs(None, "\n".join(source)).logs)
    baseline = api.filter_logs(list(rows), _params(api, case))[0]
    shown, _, fallback, ex_fallback, _, removed = api.filter_logs(
        rows, _params(api, replace(case, exclude=None))
    )
    _require(not fallback and not ex_fallback and removed == 0)
    visible = sum(
        event["taskName"] is None
        and event["message"] == _EVENT
        and _BASE + 60 <= event["timestamp"] <= _BASE + 120
        for event in (json.loads(row.content, parse_float=Decimal) for row in shown)
    )
    displaced = len({id(r) for r in baseline} - {id(r) for r in shown})
    return visible, displaced


def _harness(source, enabled):
    return delivery._harness(
        source,
        enabled,
        excluded_events=enabled,
        synthetic_input=lambda case: "\n".join(case.current),
        previous_input=lambda case: "\n".join(case.previous),
        params_for=_params,
    )


def _check(api, case, plain, observed, expected):
    delivery._same(plain, observed)
    _require(plain.reads == observed.reads == 2)
    note = observed.note
    if expected is None:
        _require(note is observed.receipt is None)
        return None
    _require(note and note["check"] == "excluded_events")
    _require(all(type(note[k]) is int for k in _KEYS))
    _require(tuple(note[k] for k in _KEYS) == expected)
    _require(
        (note["visible_without_exclusion"], note["displaced"])
        == _without_exclusion(api, case)
    )
    _require(
        note["previous_rows"] == len(case.previous)
        and note["current_rows"] == len(case.current)
    )
    public = json.dumps(note) + log_observer.describe(note)
    _require(
        not any(
            s in public
            for s in (
                "private",
                "ABCDEF1234",
                "recommendationservice",
                "timestamp",
                "digest",
            )
        )
    )
    return {k: note[k] for k in _KEYS}


def _swaps(group):
    rejected = 0
    for first in group:
        for other in group:
            if other is first:
                continue
            # Even the original serialized client and model messages are identical.
            delivery._same(first, other)
            receipt = first.receipt
            _require(receipt.visible(other.request, first.call, first.message) is None)
            _require(receipt.visible(first.request, other.call, other.message) is None)
            _require(receipt.visible(other.request, other.call, other.message) is None)
            rejected += 3
    return rejected


def reproduce(source):
    plain, observed = _harness(source, False), _harness(source, True)
    api = pinned._load(source)
    early = _line(70123)
    kept = _line(80123, message="ready", task="worker")
    late = _line(90123)
    controls = {
        "inside": (_Case((early,)), (1, 1, 1, 1, 0)),
        "other": (_Case((_line(70123, message="ready"),)), (1, 1, 0, 0, 0)),
        "outside": (_Case((_line(59123),)), (1, 0, 0, 0, 0)),
        "limited": (_Case((kept, early)), (1, 1, 1, 0, 0)),
        "retained": (_Case((kept, late)), (1, 1, 1, 1, 1)),
    }
    before = [plain(case) for case, _ in controls.values()]
    gate = Barrier(len(controls), timeout=20)
    with ThreadPoolExecutor(max_workers=len(controls)) as pool:
        after = list(
            pool.map(lambda item: observed(item[0], gate=gate), controls.values())
        )
    results = {}
    for (name, (case, expected)), old, new in zip(
        controls.items(), before, after, strict=True
    ):
        status = "success" if name in ("limited", "retained") else "no_data"
        _require(new.call.result.status.value == status)
        results[name] = _check(api, case, old, new, expected)
    swaps = _swaps(after[:3]) + _swaps(after[3:])

    # Identical occurrences from the two reads are distinct even at the same timestamp.
    tie = _line(80123)
    more = {
        "both_sources": (_Case((early,), (early,)), {}, (2, 2, 2, 1, 0)),
        "previous": (_Case((), (early,)), {}, (1, 1, 1, 1, 0)),
        "tied_previous": (_Case((kept,), (tie,)), {}, (1, 1, 1, 0, 0)),
        "tied_current": (_Case((tie,), (kept,)), {}, (1, 1, 1, 1, 1)),
        "other_displaces": (
            _Case((kept, _line(90123, message="ready"))),
            {},
            (1, 1, 0, 0, 1),
        ),
        "app_outside": (_Case((_line(70123, app_ms=59999),)), {}, (1, 1, 0, 0, 0)),
        "fixed_edges": (
            _Case((_line(60000), _line(120000)), limit=2, fixed=True),
            {},
            (2, 2, 2, 2, 0),
        ),
        "short_prefix": (
            _Case((_line(70123, source=_POD + "/server"),)),
            {},
            None,
        ),
        "other_short_prefix": (
            _Case((_line(70123, source="another/server"),)),
            {},
            None,
        ),
        "include_first": (
            _Case((early, _line(80123, message="ready")), include="ready"),
            {},
            (1, 1, 0, 0, 0),
        ),
        "no_exclusion_hit": (_Case((kept,)), {}, None),
        "no_include_hit": (_Case((early,), include="absent"), {}, None),
        "no_exclusion": (_Case((early,), exclude=None), {}, None),
        "failed_current": (_Case((early,)), {"previous_only": True}, None),
        "different_containers": (
            _Case((early,), (_line(90123, source="pod/" + _POD + "/helper"),)),
            {},
            None,
        ),
        "different_source": (
            _Case((_line(70123, source="pod/another/server"),)),
            {},
            None,
        ),
        "clipped": (
            _Case((kept, early)),
            {"budget": len(before[3].call.result.data) - 1},
            None,
        ),
    }
    for name, (case, kwargs, expected) in more.items():
        old, new = plain(case, **kwargs), observed(case, **kwargs)
        _require(log_preview.clipped(new.call.result.data) == (name == "clipped"))
        results[name] = _check(api, case, old, new, expected)
    return {
        "sha": pinned.SHA,
        "synthetic": True,
        "controls": results,
        "summary": {
            "pairs": len(results),
            "reads_per_arm": 2 * len(results),
            "same_empty": 3,
            "same_nonempty": 2,
            "swaps_rejected": swaps,
            "withheld": sum(result is None for result in results.values()),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = reproduce(args.source)
    except Exception:  # noqa: BLE001 - never expose private upstream payloads or validation errors
        parser.exit(2, "Could not verify the pinned exclusion controls.\n")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
