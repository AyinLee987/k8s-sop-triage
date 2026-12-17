"""Probe same-looking cart failures independently and measure the cost of batching."""

from __future__ import annotations

from collections import Counter
from copy import deepcopy

from experiments.business import cart_return_review, quote_batch
from scripts import quote_inquiry_trial as trial
from scripts import quote_probe_dispatch
from triage import decision_review, holmes_io, quote_batch_review, quote_targets

_CAPS = (1, 8, 16, 64)
# Expected details for scoring after all inquiries and decisions are complete.
_REFERENCE = {
    "handler": ("shippingservice", "method", ("method_return",), (), "method_return"),
    "after": ("shippingservice", "method", ("method_to_dispatch",), (), "method_to_dispatch"),
    "client": ("shippingservice", "method", ("after_inner_client",), (), "after_inner_client"),
    "recover_both": (
        "shippingservice",
        "method",
        ("method_return", "after_inner_client"),
        ("server",),
        "after_inner_client",
    ),
    "interceptor": ("shippingservice", "interceptor_only", ("without_method",), (), "without_method"),
    "payment": ("paymentservice", "unregistered", (), (), "unknown"),
    "recommendation": ("recommendationservice", "unregistered", (), (), "unknown"),
}


def _require(ok):
    if not ok:
        raise ValueError("unverified quote batch comparison")


def _reader(group):
    # This closure dies with its fresh Go panel. Each position was verified
    # against the original ID at the single tap before another request began.
    bound = {}
    for i, obs in enumerate(group["observations"]):
        start = holmes_io.parse_object(group["lines"][4 * i])
        key = start["http.req.id"]
        _require(start["message"] == "request started" and key not in bound)
        bound[key] = obs

    def read(ids):
        _require(len(ids) == len(set(ids)) and set(ids) <= bound.keys())
        # Deliberately reverse the response. Ordinal-based association would
        # accidentally work on groups with identical answers.
        rows = []
        for key in reversed(ids):
            view = cart_return_review.project(bound[key], bound=True, single=True)
            rows.append({"request": key, "page": "all", **view})
        return {"rows": rows}

    return read


def _positions(first):
    # Compare the decision observer's redacted references against the
    # verified private page, before any receiver evidence is available.
    pending = {"role": "assistant", "content": "Local review"}
    check = decision_review.review([*first, pending]).get("quote_check")
    _require(check and check["receiver"] == check["method_entry"] == "unknown")
    (group,) = quote_targets.fresh(first)
    _require(group.issued == 1)
    (page,) = check["new_pairs"]["pages"]
    _require(holmes_io._same_json(check["decision"], group.decision))
    _require(holmes_io._same_json(check["new_pairs"]["count"], len(group.targets)))
    _require(
        holmes_io._same_json(
            page,
            {
                "issued": group.issued,
                "lines": [[t.error_line, t.completion_line] for t in group.targets],
            },
        )
    )
    return group.targets


def _freeze(session, read, cap):
    session.frontend()
    first = deepcopy(session.messages)
    targets = _positions(first)
    checks = []
    sizes = []
    for start in range(0, len(targets), cap):
        batch = targets[start : start + cap]
        requests = [t.request for t in batch]
        response = session.batch(requests, read)
        result = quote_batch_review.review(batch, response)
        _require(result is not None and len(result) == len(requests))
        checks.extend(result)
        sizes.append(trial._bytes(session))
    _require(len(sizes) + 1 == session.reads == len(session.history))
    _require(holmes_io._same_json(first, session.messages[:2]))
    # Repeat once after consolidation, not as part of the probe budget.
    if cap == max(_CAPS):
        _require(session.batch(requests, read, blocked=True) is None)
        _require(session.reads == 2 and len(session.history) == 3)
    return first, tuple(checks), tuple(sizes)


def _details(item):
    return item.registered, item.reach, item.events, item.recoveries, item.terminal


def _grade(checks, observations):
    expected = [_REFERENCE[row["case"]] for row in observations]
    _require(len(checks) == len(expected))
    for i, (item, answer) in enumerate(zip(checks, expected, strict=True)):
        _require((item.error_line, item.completion_line) == (2 * i + 1, 2 * i + 2))
        _require(_details(item) == answer)
    first = _details(checks[0])
    wrong = sum(first != truth for truth in expected)
    return {
        "targets": len(expected),
        "uncited_if_first_only": len(expected) - 1,
        "incorrect_if_copied": wrong,
        "other_receiver": sum(item.reach == "unregistered" for item in checks),
        "terminal": sum(item.terminal != "unknown" for item in checks),
        "recovered": sum(bool(item.recoveries) for item in checks),
    }


def measure(api, logs, groups):
    _require(len(groups) == len(quote_batch.SIZES) * len(quote_batch.MODES))
    example = {}
    totals = {name: Counter() for name in quote_batch.MODES}
    dispatches = Counter(frontend=0, probes=0, blocked=0)
    costs = {n: Counter() for n in _CAPS}
    for j, group in enumerate(groups):
        prior = None
        for cap in _CAPS:
            session = quote_probe_dispatch.BatchSession(api, logs, group["lines"])
            first, checks, sizes = _freeze(session, _reader(group), cap)
            _require(holmes_io._same_json(first, example.setdefault(len(checks), first)))
            _require(prior is None or checks == prior)
            prior = checks
            cost = costs[cap]
            cost["calls"] += len(sizes)
            cost["bytes"] += sum(sizes)
            cost["peak_bytes"] = max(cost["peak_bytes"], max(sizes))
            cost["first_covered"] += min(cap, len(checks))
            cost["covered"] += len(checks)
            dispatches["frontend"] += 1
            dispatches["probes"] += session.reads - 1
            dispatches["blocked"] += len(session.history) - session.reads
        mode = quote_batch.MODES[j % len(quote_batch.MODES)]
        totals[mode].update(_grade(checks, group["observations"]))
    _require(not api.counts.errors and not api.counts.backend_calls)
    _require(dispatches["blocked"] == len(groups))
    return {
        "dispatches": dict(dispatches),
        "groups": {k: dict(v) for k, v in totals.items()},
        "costs": [{"cap": n, **values} for n, values in costs.items()],
    }


def run(source, logs_source, frontend, repeats=1):
    return trial._repeat(source, logs_source, frontend, repeats, quote_batch.capture, measure)


def main(argv=None):
    trial._main(argv, __doc__, run)


if __name__ == "__main__":
    main()
