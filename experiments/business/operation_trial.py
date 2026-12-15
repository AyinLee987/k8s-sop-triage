"""Compare one completion field with independent client and OTLP evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory

from triage import http_check, http_receipts, operation_log
from triage.http_links import Hop

from . import journey, runtime, upstream
from . import journey_trace as jt
from .lab import _write

_MODES = ("single", "paired", "traced")
_FAILED = Hop("GET", "/cart", 500)


def _evidence(raw, logs):
    tasks = [client["requests"] for client in raw]
    entries = []
    truth = []
    for front in logs:
        journey._http(front)
        owned = []
        for row in front:
            if row.get("message") == "request complete":
                entries.append(operation_log.project(row))
                owned.append(http_receipts.digest(row["http.req.id"]))
            elif "lab.operation" in row:
                raise ValueError("unnecessary operation tag on another event")
        truth.append(owned)
    # Sever session groupings and delivery order before the lookup. The
    # evaluator keeps the list of server IDs observed per synthetic session.
    entries.sort(key=lambda x: x[1])
    return tasks, entries, truth


def _grade(joined, entries, truth):
    return [[entries[i][1] for request in group for i in request.indices] for group in joined] == truth


def _check(raw, logs, mode, capture):
    tasks, entries, truth = _evidence(raw, logs)
    joined = operation_log.link(tasks, entries)
    if not _grade(joined, entries, truth) or not _grade(
        operation_log.link(tasks, entries[::-1]), entries[::-1], truth
    ):
        raise ValueError("operation tags disagree with session ownership")
    receipts = None
    archive = None
    if mode == "single":
        if any("receipts" in c for c in raw):
            raise ValueError("single-source trial used extra responses")
    else:
        receipts = [c["receipts"] for c in raw]
        operation_log.corroborate(tasks, entries, receipts)
    if mode == "traced":
        _, spans, _, index = jt._check(capture, raw, logs)
        http_check.verify(tasks, spans, receipts, index.references, operations=entries)
        archive = (spans, index.references)
    return joined, (tasks, entries, truth, receipts, archive)


def _accept(test, *args, **kwargs):
    try:
        test(*args, **kwargs)
    except ValueError:
        return 0
    return 1


def _swapped_spans(archive, a, b):
    spans, front = archive
    by_span = {span: key for span, key, _ in front}
    lookup = {by_span[r["span_id"]]: i for i, r in enumerate(spans)}
    x, y = lookup[a], lookup[b]
    changed = spans.copy()
    for i, j in ((x, y), (y, x)):
        changed[i] = {
            **spans[i],
            "trace_id": spans[j]["trace_id"],
            "parent_span_id": spans[j]["parent_span_id"],
        }
    return changed


def _alter(tasks, entries, truth, receipts, archive):
    """All comparisons in a row use the same pair in the very same burst."""
    for i in range(len(entries)):
        if _accept(operation_log.link, tasks, entries[:i] + entries[i + 1 :]):
            raise ValueError("missing completion silently accepted")
    failed = [i for i, entry in enumerate(entries) if entry[2] == _FAILED]
    owner = {r["parent_span_id"]: r["method"] for group in tasks for r in group}
    scores = {"same": Counter(), "different": Counter()}
    for i, j in combinations(failed, 2):
        p, a, h = entries[i]
        q, b, _ = entries[j]
        counts = scores["same" if owner[p] == owner[q] else "different"]
        counts["pairs"] += 1
        changed = entries.copy()
        changed[i] = (q, a, h)
        changed[j] = (p, b, h)
        result = operation_log.link(tasks, changed)
        if _grade(result, changed, truth):
            raise ValueError("swapped operations escaped session grading")
        counts["single_accepted"] += 1
        if receipts is None:
            continue
        swap = {a: b, b: a}
        altered = [[[swap.get(k, k) for k in step] for step in group] for group in receipts]
        for name, log, client in (
            ("log", changed, receipts),
            ("client", entries, altered),
            ("both", changed, altered),
        ):
            counts[f"paired_{name}"] += _accept(operation_log.corroborate, tasks, log, client)
        if archive is None:
            continue
        spans, front = archive
        modified = _swapped_spans(archive, a, b)
        counts["two_without_log"] += _accept(http_check.verify, tasks, modified, altered, front)
        channels = {"log": changed, "client": altered, "trace": modified}
        for number in range(1, 4):
            for sources in combinations(channels, number):
                updates = {k: channels[k] for k in sources}
                counts[f"traced_{number}"] += _accept(
                    http_check.verify,
                    tasks,
                    updates.get("trace", spans),
                    updates.get("client", receipts),
                    front,
                    operations=updates.get("log", entries),
                )
    return {"missing_rejected": len(entries), "exchanges": scores}


def _burst(root, python, url, mode, capture):
    raw, logs = jt.collect_burst(root, python, url, capture_headers=mode != "single")
    groups, inputs = _check(raw, logs, mode, capture)
    counts = Counter()
    for task, chain in zip(jt._TASKS, groups, strict=True):
        expected = "direct_get" if task == "viewCart" else "redirect_get"
        if [r.failure for r in chain if r.failure] != [expected]:
            raise ValueError("incorrect failure classification")
        counts[expected] += 1
        if task == "checkout":
            if chain[-1].client != Hop("POST", "/cart/checkout", 200):
                raise ValueError("missing checkout control")
            counts["checkout_returned"] += 1
    return {"verified": len(inputs[1]), **counts, **_alter(*inputs)}


def _control(root, python, url, arm, mode, capture):
    raw, front, events, left = journey._request(
        root, python, url, "checkout", journey.ARMS[arm], trace=True, capture_headers=mode != "single"
    )
    submitted, accepted = journey._verify_actions(
        front, journey._generator(raw), journey._http(front), "checkout", arm, False, False, False
    )
    receipt, cart = journey._verify_outcome(events, left, arm, submitted, accepted, (0, 0))
    (group,), _ = _check([raw], [front], mode, capture)
    return {
        "case": arm,
        "client": group[1].client.status,
        "cart_path": [f"{r.method} {r.status}" for r in group[1].server],
        "failure": group[1].failure,
        "independent_add_ok": any(r["method"] == "AddItem" for r in cart),
        "ordered_units": sum(receipt["items"]),
    }


def run(source, python, repeats, mode):
    if mode not in _MODES or type(repeats) is not int or not 1 <= repeats <= 10 or not python.is_file():
        raise ValueError("expected local interpreter, supported mode and 1 to 10 repeats")
    traced = mode == "traced"
    with TemporaryDirectory(prefix="journey-op-") as tmp:
        root = Path(tmp) / "lab"
        upstream.copy_sources(root, source)
        journey._prepare(source, root)
        runtime.offline_build(
            root,
            journey="as_is",
            trace_journey=traced,
            operation_log="single" if mode == "single" else "paired",
        )
        capture = jt.Capture(root) if traced else None
        with runtime.services(
            root, root / "probe.control", root / "events.jsonl", amounts=True, trace_journey=traced
        ) as url:
            journey._trial(root, python, url, "as_is", "normal")
            controls = [_control(root, python, url, arm, mode, capture) for arm in jt._CONTROLS]
            bursts = [_burst(root, python, url, mode, capture) for _ in range(repeats)]
            journey._trial(root, python, url, "as_is", "normal")
        if traced:
            capture.finish()
        elif any((root / name).exists() for name in ("spans.jsonl", "rpcsink.log", "rpcsink" + runtime.EXE)):
            raise ValueError("unexpected collector in a log-only trial")
    return {
        "schema": "journey-operation-v1",
        "mode": mode,
        "upstream": upstream.REVISION,
        "locustfile_sha256": journey.journey_client.SCRIPT,
        "requirements_sha256": journey.journey_client.LOCK,
        "controls": controls,
        "bursts": bursts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--client-python", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=_MODES, default="single")
    parser.add_argument("--repeats", type=int, default=4)
    args = parser.parse_args()
    if args.out.exists() or not args.out.parent.is_dir():
        parser.error("use a new file in an existing directory")
    data = run(args.source.absolute(), args.client_python.absolute(), args.repeats, args.mode)
    _write(args.out, data)
    print(f"verified {args.repeats} bursts and {len(data['controls'])} controls ({args.mode})")


if __name__ == "__main__":
    main()
