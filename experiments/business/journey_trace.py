"""Verify synthetic Locust parents against frontend HTTP spans on loopback only."""

from __future__ import annotations

import argparse
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory

from triage import http_check, http_receipts
from triage.holmes_io import parse_object
from triage.http_links import Hop, link

from . import journey as j
from . import runtime, upstream
from .lab import _write

_TASKS = ("viewCart", "addToCart", "viewCart", "checkout") * 2 + ("viewCart",)
_CONTROLS = ("normal", "before_write", "after_write", "view_failure")


class Capture:
    """An exact number of unique HTTP spans is known from the held-out server log."""

    def __init__(self, root):
        self.path = root / "spans.jsonl"
        self.snapshot = b""

    def take(self, count, timeout=7):
        until = time.monotonic() + timeout
        while True:
            try:
                data = self.path.read_bytes()
            except PermissionError:
                if time.monotonic() >= until:
                    raise
            else:
                if not data.startswith(self.snapshot) or (data and not data.endswith(b"\n")):
                    raise ValueError("partial or non-monotonic trace export")
                rows = [parse_object(line) for line in data[len(self.snapshot) :].splitlines()]
                if any("conflict" in row for row in rows) or len(rows) > count:
                    raise ValueError("conflicting or unexpected frontend spans")
                if len(rows) == count:
                    self.snapshot = data
                    return rows
            if time.monotonic() >= until:
                raise RuntimeError("incomplete OTLP export")
            time.sleep(0.025)

    def finish(self):
        if self.path.read_bytes() != self.snapshot:
            raise ValueError("late frontend spans")


def _truth(logs):
    """Only the grader sees the sessions and server log. Check each request twice."""
    truth = []
    for front in logs:
        server = j._http(front)
        starts = [f.get("lab.span") for f in front if f.get("message") == "request started"]
        ends = [f.get("lab.span") for f in front if f.get("message") == "request complete"]
        if not starts or starts != ends or len(set(starts)) != len(starts) or not all(starts):
            raise ValueError("server log missing independent span key")
        truth.append(
            tuple((k, Hop(r["method"], r["route"], r["status"])) for k, r in zip(ends, server, strict=True))
        )
    return truth


def _paths(joined, keys):
    return [
        tuple((keys[i], hop) for req in group for i, hop in zip(req.indices, req.server, strict=True))
        for group in joined
    ]


class Responses:
    """The receipt lookup sees only request IDs. Cross-checks can also use the server span key."""

    def __init__(self, raw, logs):
        self.client = [[Hop(r["method"], r["route"], r["status"]) for r in c["requests"]] for c in raw]
        self.receipts = [c["receipts"] for c in raw]
        rows = []
        for front in logs:
            ends = [r for r in front if r.get("message") == "request complete"]
            for log, http in zip(ends, j._http(front), strict=True):
                key = http_receipts.digest(log["http.req.id"])
                rows.append((key, Hop(http["method"], http["route"], http["status"]), log["lab.span"]))
        rows.sort(key=lambda t: t[0])
        self.references = [(k, key, hop) for key, hop, k in rows]
        self.frontend = [(key, hop) for key, hop, _ in rows]
        self.keys = [k for _, _, k in rows]
        self.by_span = {k: key for key, _, k in rows}

    def exchanged(self, swap):
        receipts = self.receipts
        if swap:
            a, b = map(self.by_span.__getitem__, swap)
            change = {a: b, b: a}
            receipts = [[[change.get(k, k) for k in step] for step in task] for task in receipts]
        return receipts

    def paths(self, swap=None):
        checked = http_receipts.link(self.client, self.exchanged(swap), self.frontend)
        return _paths(checked, self.keys)


def _fault_checks(tasks, spans, truth, responses):
    """Mutate copies of the captured projection without issuing any more requests."""
    for i, span in enumerate(spans):
        # Identical raw re-exports have already been deduplicated at the receiver.
        # Here a new ID represents a second request with the same parent.
        retry = {**span, "span_id": "b" * 64}
        for broken in (spans[:i] + spans[i + 1 :], [*spans, retry]):
            try:
                link(tasks, broken)
            except ValueError:
                continue
            raise ValueError("incomplete or extra request accepted")

    def counters():
        return {
            "tested": 0,
            "passed_structure_only": 0,
            "passed_receipts_only": 0,
            "passed_cross_check": 0,
            "passed_cross_check_receipts_only": 0,
            "passed_coordinated_swap": 0,
        }

    groups = {"same_origin": counters(), "different_origin": counters()}
    origin = {(r["trace_id"], r["parent_span_id"]): r["method"] for task in tasks for r in task}
    failed = [
        i for i, s in enumerate(spans) if s["route"] == "/cart" and s["method"] == "GET" and s["code"] == 500
    ]

    def accepted(projection, swap):
        try:
            http_check.verify(tasks, projection, responses.exchanged(swap), responses.references)
        except http_check.Disagreement:
            return False
        return True

    ids = [s["span_id"] for s in spans]
    for a, b in combinations(failed, 2):
        # Swap only the two trace assignments, then only the two client
        # receipts, then both. The session record always remains unchanged.
        x, y = spans[a], spans[b]
        fields = ("trace_id", "parent_span_id")
        left, right = (tuple(r[k] for k in fields) for r in (x, y))
        group = groups["same_origin" if origin[left] == origin[right] else "different_origin"]
        group["tested"] += 1
        swap = (ids[a], ids[b])
        changed = responses.paths(swap)
        group["passed_cross_check_receipts_only"] += int(accepted(spans, swap))
        if changed == truth:
            raise ValueError("wrong receipts escaped the session check")
        group["passed_receipts_only"] += 1
        damaged = spans.copy()
        damaged[a] = {**x, **dict(zip(fields, right))}
        damaged[b] = {**y, **dict(zip(fields, left))}
        try:
            joined = link(tasks, damaged)
        except ValueError:
            continue
        projected = _paths(joined, ids)
        group["passed_structure_only"] += 1
        group["passed_cross_check"] += int(accepted(damaged, None))
        group["passed_coordinated_swap"] += int(accepted(damaged, swap))
        if projected == truth:
            raise ValueError("wrong parent assignments escaped the session check")
    return {
        "missing_rejected": len(spans),
        "extra_rejected": len(spans),
        "swaps": groups,
    }


def _check(capture, raw, logs):
    tasks = [r["requests"] for r in raw]
    truth = _truth(logs)
    spans = capture.take(sum(map(len, truth)))
    responses = Responses(raw, logs)
    joined = http_check.verify(tasks, spans, responses.receipts, responses.references)
    ids = [s["span_id"] for s in spans]
    if not (
        _paths(joined, ids) == responses.paths() == truth
        and _paths(link(tasks, spans[::-1]), ids[::-1]) == truth
    ):
        raise ValueError("linkage disagrees with the independent session record")
    return joined, spans, truth, responses


def _control(root, python, url, capture, arm):
    raw, front, events, remaining = j._request(root, python, url, "checkout", j.ARMS[arm], trace=True)
    client = j._generator(raw)
    submitted, accepted = j._verify_actions(front, client, j._http(front), "checkout", arm, False, False, False)
    receipt, cart = j._verify_outcome(events, remaining, arm, submitted, accepted, (0, 0))
    (group,), spans, _, _ = _check(capture, [raw], [front])
    return {
        "case": arm,
        "frontend_spans": len(spans),
        "cart_client_status": group[1].client.status,
        "cart_server_status": [r.status for r in group[1].server],
        "failure_at": group[1].failure,
        "checkout_status": group[-1].client.status,
        "independent_add_ok": any(r["method"] == "AddItem" for r in cart),
        "ordered_units": sum(receipt["items"]),
    }


def collect_burst(root, python, url, *, capture_headers=True):
    # The session prefix chooses the fixture arm. The linker never receives it.
    sessions = ["b05e0001-" + ("d" if task == "viewCart" else "a") + str(uuid.uuid4())[10:] for task in _TASKS]
    control, front, events = root / "probe.control", root / "front.log", root / "events.jsonl"
    offset, mark = front.stat().st_size, events.stat().st_size
    with control.open("x", encoding="ascii") as file:
        file.write(f"Jburst {int(time.time())}")
    try:
        with ThreadPoolExecutor(max_workers=len(sessions)) as pool:
            jobs = [
                pool.submit(
                    j._client,
                    root,
                    python,
                    url,
                    session,
                    task,
                    False,
                    trace=True,
                    capture_headers=capture_headers,
                )
                for task, session in zip(_TASKS, sessions, strict=True)
            ]
            raw = [job.result() for job in jobs]
    finally:
        control.unlink(missing_ok=True)
    history = j._lines(events, mark)
    injected = [r for r in history if r.get("method") == "journey.burst"]
    if (
        len(injected) != 9
        or len({r["session"] for r in injected}) != 9
        or any(r["status"] != "Unavailable" for r in injected)
    ):
        raise ValueError("incomplete synchronized failure")
    rows = j._lines(front, offset)
    logs = [[r for r in rows if r.get("session") == session] for session in sessions]
    if len(set(sessions))!=len(sessions) or any(
        r.get("session") not in sessions for r in rows
        if r.get("message") in ("request started","request complete")
    ):
        raise ValueError("unexpected frontend activity in loopback burst")
    return raw, logs


def _burst(root, python, url, capture, *, partial=False):
    raw, logs = collect_burst(root, python, url)
    tasks = [c["requests"] for c in raw]
    joined, spans, truth, responses = _check(capture, raw, logs)
    ends = []
    for task, group in zip(_TASKS, joined, strict=True):
        direct = task == "viewCart"
        request = group[0 if direct else 1]
        checkout = task == "checkout"
        if (
            len(group) != (1 if direct else 3 if checkout else 2)
            or request.failure != ("direct_get" if direct else "redirect_get")
            or any(r.failure and r is not request for r in group)
        ):
            raise ValueError("unexpected causal path")
        last = spans[request.indices[-1]]
        ends.append(
            (
                last["start_ns"] + last["duration_ns"],
                request.failure,
                group[-1].client.status if checkout else None,
            )
        )
    ends.sort(key=lambda a: a[0])
    result = {
        "tasks": len(tasks),
        "client_requests": sum(map(len, tasks)),
        "verified_spans": len(spans),
        "completion_width_ns": ends[-1][0] - ends[0][0],
        "unique_end_times": len({e[0] for e in ends}),
        "failed_cart_gets": [
            {"offset_ns": t - ends[0][0], "source": kind, "checkout_status": code} for t, kind, code in ends
        ],
        **_fault_checks(tasks, spans, truth, responses),
    }
    if partial:
        from .partial_trial import evaluate

        result["partial"] = evaluate(tasks, spans, responses.receipts, responses.references, truth)
    return result


def run(source, python, repeats, *, partial=False):
    if type(repeats) is not int or not 1 <= repeats <= 10 or not python.is_file():
        raise ValueError("supply the local pinned interpreter and 1 to 10 repeats")
    with TemporaryDirectory(prefix="journey-links-") as tmp:
        root = Path(tmp) / "lab"
        upstream.copy_sources(root, source)
        j._prepare(source, root)
        runtime.offline_build(root, journey="as_is", trace_journey=True)
        capture = Capture(root)
        with runtime.services(
            root, root / "probe.control", root / "events.jsonl", amounts=True, trace_journey=True
        ) as url:
            # Warm-up and recovery requests have no synthetic parent.
            j._trial(root, python, url, "as_is", "normal")
            controls = [_control(root, python, url, capture, arm) for arm in _CONTROLS]
            bursts = [_burst(root, python, url, capture, partial=partial) for _ in range(repeats)]
            j._trial(root, python, url, "as_is", "normal")
        capture.finish()
    return {
        "schema": "journey-partial-v3" if partial else "journey-links-v3",
        "upstream": upstream.REVISION,
        "locustfile_sha256": j.journey_client.SCRIPT,
        "requirements_sha256": j.journey_client.LOCK,
        "controls": controls,
        "bursts": bursts,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--client-python", type=Path, required=True)
    cli.add_argument("--repeats", type=int, default=4)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--partial", action="store_true", help="replay missing evidence and swapped assignments")
    args = cli.parse_args()
    if args.out.exists() or not args.out.parent.is_dir():
        cli.error("choose a new file in an existing directory")
    data = run(args.source.absolute(), args.client_python.absolute(), args.repeats, partial=args.partial)
    _write(args.out, data)
    print(f"verified {len(data['bursts'])} bursts and {len(data['controls'])} individual controls")


if __name__ == "__main__":
    main()
