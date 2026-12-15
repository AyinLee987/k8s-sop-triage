"""What can two identical checkout summaries hide? Use synthetic completions only.

The original crossover matrix partitions checkout versus *all* other
requests, so it cannot attribute those other requests to individual routes.
Even the full table describes frontend endpoints, not backend causes.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from triage import checkout_cross, remediate, route_prompt, route_snapshot
from triage.kube import KubeResult

_ORDER = "POST /cart/checkout"
_PRODUCT = "GET /product/0PUK6V6EV0"
_CART = "GET /cart"
_ADD = "POST /cart"
_CURRENCY = "POST /setCurrency"
_COMMON = [(_ORDER, ms, 200) for ms in (100, 250, 300)]


def _cases():
    # Each question counts raw HTTP observations. A displayed target, when
    # available, must be recoverable from its named column in the rendered table.
    yield (
        "slow_5xx",
        "商品页耗时 ≥180 毫秒且返回 5xx 的请求数",
        lambda route, ms, status: route == _PRODUCT and ms >= 180 and status >= 500,
        ("GET /product/*", "ge180_5xx"),
        [(_PRODUCT, 20, 500), (_PRODUCT, 320, 404)],
        [(_PRODUCT, 20, 404), (_PRODUCT, 320, 500)],
    )
    yield (
        "slow_add",
        "耗时 ≥180 毫秒的加购请求数",
        lambda route, ms, status: route == _ADD and ms >= 180,
        (_ADD, "ge180"),
        [(_ADD, 20, 302), (_CART, 320, 200)],
        [(_ADD, 320, 302), (_CART, 20, 200)],
    )
    yield (
        "currency_5xx",
        "切换货币接口返回 5xx 的请求数",
        lambda route, ms, status: route == _CURRENCY and status >= 500,
        (_CURRENCY, "s5"),
        [(_PRODUCT, 20, 500), (_CURRENCY, 20, 302)],
        [(_PRODUCT, 20, 200), (_CURRENCY, 20, 500)],
    )
    # Swap two interior observations between routes. Even a private
    # histogram of all non-checkout times would stay unchanged.
    yield (
        "strict_cart",
        "查看购物车耗时严格大于 180 毫秒的请求数",
        lambda route, ms, status: route == _CART and ms > 180,
        None,
        [(_CART, ms, 200) for ms in (50, 180, 200)] + [("GET /", ms, 200) for ms in (50, 181, 200)],
        [(_CART, ms, 200) for ms in (50, 181, 200)] + [("GET /", ms, 200) for ms in (50, 180, 200)],
    )
    # Keep each route's error count and even the private global non-error
    # latency total fixed. A slow 4xx and a slow 5xx are distinct conditions.
    yield (
        "slow_cart_4xx",
        "查看购物车耗时 ≥180 毫秒且返回 4xx 的请求数",
        lambda route, ms, status: route == _CART and ms >= 180 and 400 <= status < 500,
        None,
        [(_CART, 20, 404), (_CART, 320, 200), ("GET /", 20, 200), ("GET /", 320, 404)],
        [(_CART, 20, 200), (_CART, 320, 404), ("GET /", 20, 404), ("GET /", 320, 200)],
    )


def _line(index, route, ms, status):
    method, path = route.split()
    return json.dumps(
        {
            "message": "request complete",
            "timestamp": "2000-01-01T00:00:10Z",
            "session": f"synthetic-visitor-{index}",
            "http.req.id": f"synthetic-request-{index}",
            "http.req.method": method,
            "http.req.path": path,
            "http.resp.took_ms": ms,
            "http.resp.status": status,
        }
    )


def _poll(events, render):
    body = "\n".join(_line(i, *event) for i, event in enumerate(events))
    samples = []
    stats = remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
        "2000-01-01T00:00:00Z",
        min_seconds=0,
        max_seconds=0,
        on_sample=lambda *sample: samples.append(sample),
    )
    (sample,) = samples
    snapshot = route_snapshot.capture(*sample)
    matrix = checkout_cross.count(sample[1])
    if (
        len(sample[1]) != len(events)
        or not snapshot
        or not checkout_cross.valid(matrix, stats)
        or not route_snapshot.strict_compatible(stats, snapshot["routes"], matrix)
    ):
        raise ValueError("synthetic poll was not faithfully captured")
    return {
        "stats": stats,
        "summary": remediate.describe(stats, checkout=True),
        "compact": render(snapshot),
        "full": route_prompt.section(stats, snapshot),
        "matrix": matrix,
    }


def _read(table, target):
    route, column = target
    prefix = f"{route} | "
    (line,) = [s.removeprefix(prefix) for s in table.splitlines() if s.startswith(prefix)]
    return int(line.split()[route_snapshot.FIELDS.index(column)])


def _compare(question, predicate, target, left, right, *, render):
    inputs = [_COMMON + left, _COMMON + right]
    truth = [sum(predicate(*event) for event in events) for events in inputs]
    a, b = (_poll(events, render) for events in inputs)
    equal = {key: a[key] == b[key] for key in ("stats", "summary", "compact", "matrix")}
    if truth[0] == truth[1] or not all(equal.values()):
        raise ValueError("expected a changed answer hidden by identical short observations")
    tables = [a["full"], b["full"]]
    if target is None:
        if tables[0] != tables[1]:
            raise ValueError("control acquired a distinguishing route table")
    elif [_read(table, target) for table in tables] != truth:
        raise ValueError("rendered route values disagree with raw completions")
    return {
        "question": question,
        "truth": truth,
        "summary": a["summary"],
        "compact": a["compact"],
        "summary_equal": equal["summary"],
        "compact_equal": equal["compact"],
        "matrix_equal": equal["matrix"],
        "matrix": a["matrix"],
        "samples": [
            [
                {"route": "GET /product/*" if route == _PRODUCT else route, "ms": ms, "status": status}
                for route, ms, status in events
            ]
            for events in inputs
        ],
        "full_different": tables[0] != tables[1],
        "column": list(target) if target else None,
        "tables": tables,
    }


def reproduce():
    from experiments.log_sample.route_trial import _short

    cases = {name: _compare(*args, render=_short) for name, *args in _cases()}
    return {
        "version": 1,
        "synthetic": True,
        "summary": {
            "pairs": len(cases),
            **{
                key: sum(case[key] for case in cases.values())
                for key in ("summary_equal", "compact_equal", "matrix_equal", "full_different")
            },
        },
        "cases": cases,
    }
