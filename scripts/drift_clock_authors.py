"""One-shot public dispatches, reviewed by their own authors. Never execute archived requests."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage import (
    decision_log_time,
    holmes_io,
    log_observer,
    log_precision,
    log_window_preflight,
)
from triage.redecision import require

_DATA = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
_BASE = datetime(2026, 1, 15, tzinfo=UTC)
_DAY = int(_BASE.timestamp()) * 1000


@dataclass(frozen=True)
class Task:
    pod: str
    word: str
    event: str
    before: int
    after: int

    def bounds(self):
        center = datetime.fromisoformat("2026-01-15T" + self.event + "Z") - _BASE
        offset = center.seconds * 1000 + center.microseconds // 1000
        return (_DAY + offset - self.before, _DAY + offset + self.after)


# Event and offsets come from each assignment, independently of any submitted timestamps.
TASKS = (
    (
        Task("checkoutservice-blue", "deadline", "12:03:14.630", 130, 200),
        Task("frontend-green", "gateway", "12:03:18.000", 2000, 3000),
        Task("paymentservice-blue", "charge", "12:03:22.250", 700, 1100),
        Task("cartservice-green", "failed", "12:03:25.800", 300, 200),
    ),
    (
        Task("frontend-amber", "proxy", "09:20:02.125", 875, 375),
        Task("shippingservice-blue", "quote", "09:20:05.600", 500, 400),
        Task("checkoutservice-green", "submit", "09:20:08.510", 290, 350),
        Task("paymentservice-amber", "deadline", "09:20:17.000", 3000, 1000),
    ),
    (
        Task("emailservice-amber", "retry", "18:00:20.000", 1000, 4000),
        Task("checkoutservice-amber", "timeout", "18:00:25.250", 200, 750),
        Task("currencyservice-blue", "rate", "18:00:30.880", 1180, 430),
        Task("frontend-blue", "reset", "18:00:36.450", 125, 199),
    ),
)


def fixture(name):
    return holmes_io.parse_json((_DATA / ("dispatch_clock_" + name + ".json")).read_text(encoding="utf-8"))


def revise(batch, changes):
    require(type(changes) is list)
    calls = [dict(p) for p in batch]
    seen = set()
    for row in changes:
        require(type(row) is dict and row.keys() == {"request", "edits", "reason"})
        n, edits = row["request"], row["edits"]
        require(type(n) is int and 1 <= n <= len(calls) and n not in seen)
        require(type(edits) is dict and edits and type(row["reason"]) is str and row["reason"].strip())
        require(
            all(
                k not in calls[n - 1] or not holmes_io._same_json(calls[n - 1][k], v)
                for k, v in edits.items()
            )
        )
        calls[n - 1].update(edits)
        seen.add(n)
    return calls


def _probe(api, task, args, effective, stamps):
    # No free-form expressions or historical inputs. Match mixed case and reject an in-window decoy.
    require(args["filter"] == task.word and not args["exclude_filter"] and args["limit"] == 50)
    params = api.FetchPodLogsParams(**args)
    captured = []

    def bounds(**kw):
        b = api.TimeFilter(**kw)
        captured.append((b.start_ms, b.end_ms))
        return b

    logs = [
        api.StructuredLog(timestamp_ms=s, container="web", content=task.word.upper())
        for s in reversed(stamps)
    ]
    logs.append(api.StructuredLog(timestamp_ms=effective[0], container="web", content="unrelated"))
    results = log_observer._local(api.filter_logs, TimeFilter=bounds)(logs, params)[0]
    require(captured == [effective])
    require(all(r.content == task.word.upper() for r in results))
    return [r.timestamp_ms for r in results]


def observe(task, call, mode, api=None):
    a, b = task.bounds()
    p = decision_log_time._expanded(call)
    require(p["pod_name"] == task.pod and p["namespace"] == "boutique")
    require(
        p["filter"] == task.word
        and p["exclude_filter"] is None
        and type(p["limit"]) is int
        and p["limit"] == 50
    )
    window = log_window_preflight.predict(p, mode=mode)
    require(window is not None)
    x, y = window.requested
    # Five required lines, two adjacent negatives, and an outside whole-second control if distinct.
    inner = [a, a + 1, (a + b) // 2, b - 1, b]
    probes = sorted({a - 1, *inner, b + 1, a // 1000 * 1000})
    left, right = window.effective
    expected = [n for n in probes if left <= n <= right]
    if api is not None:
        require(_probe(api, task, p, window.effective, probes) == expected)
    retained = [n for n in expected if a <= n <= b]
    return {
        "advertised_ok": 0 <= a - x <= 999 and 0 <= y - b <= 999,
        "covered": 0 <= a - left <= 999 and 0 <= right - b <= 999,
        "disjoint": window.disjoint,
        "empty_signal": not expected,
        "inside": len(retained),
        "outside": len(expected) - len(retained),
        "effective": [
            (datetime.fromtimestamp(n // 1000, tz=UTC).strftime("%H:%M:%S") + f".{n % 1000:03d}")
            for n in (left, right)
        ],
    }


def collect(source=None):
    apis = {}
    if source is not None:
        from scripts.drift_window_controls import executors

        apis = executors(source)
    upstream, fixed = log_window_preflight.UPSTREAM, log_precision.MODE
    summary, cases = {}, []
    inputs = zip(TASKS, fixture("drafts"), fixture("first_review"), fixture("preview_review"), strict=True)
    for author, (tasks, batch, first, second) in enumerate(inputs, 1):
        require(len(tasks) == len(batch))
        initial = revise(batch, first)
        assisted = revise(initial, second)
        for n, (task, draft, review, final) in enumerate(
            zip(tasks, batch, initial, assisted, strict=True), 1
        ):
            row = {"author": author, "request": n}
            for label, call, mode in (
                ("draft", draft, upstream),
                ("self", review, upstream),
                ("preview", final, upstream),
                ("fixed_original", draft, fixed),
            ):
                facts = observe(task, call, mode, apis.get(mode))
                require(facts["advertised_ok"])
                row[label] = facts
                changed = [k for k in draft if call.get(k) != draft[k]] + sorted(call.keys() - draft.keys())
                facts["changed"] = changed
                old = row["draft"]["covered"]
                counts = summary.setdefault(label, Counter())
                counts.update(
                    requests=1,
                    complete=int(facts["covered"]),
                    inside=facts["inside"],
                    outside=facts["outside"],
                    fully_disjoint=int(facts["disjoint"]),
                    short_nonempty=int(not facts["covered"] and not facts["empty_signal"]),
                    edited=int(bool(changed)),
                    fixed=int(not old and facts["covered"]),
                    changed_good=int(old and bool(changed)),
                    broken=int(old and not facts["covered"]),
                    end_only_on_short=int(not old and changed == ["end_time"]),
                )
            cases.append(row)
    return {"executor_verified": bool(apis), "counts": summary, "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="Verify the pinned filter and millisecond implementation")
    options = parser.parse_args()
    print(json.dumps(collect(options.source), sort_keys=True, allow_nan=False))
