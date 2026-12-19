"""Print two bounded Loki range probes. Never send them or assume the sources agree."""

from __future__ import annotations

import argparse
import json

from triage import log_control, log_window_preflight

from . import pod_slow

MS = 10**6
_SPAN = {"alert": 120000, "cart": 720000}


def _query(scope, pod):
    # The denominator is intentional. Just one extra FAST line may flip the decision.
    expr = pod_slow.expressions(scope)["total"]
    head = "sum by (pod) ( count_over_time( "
    tail = " [12m] ) )" if scope == "cart" else " [2m] ) )"
    if (
        not expr.startswith(head)
        or not expr.endswith(tail)
        or expr.count('pod!=""') != 1
        or not expr[: -len(tail)].endswith('| __error__="" | keep pod')
    ):
        raise ValueError("unexpected total metric")
    body = expr[len(head) : -len(tail)].replace('pod!=""', f'pod="{pod}"')
    return body + ' | line_format "edge"'


def plan(*, pod, start, end, scope, mode):
    """Use the two tool clock modes explicitly, never infer a mode from the reply."""
    if (
        scope not in _SPAN
        or not log_control._identified("boutique", pod, "frontend")
        or not all(type(t) is str and t.endswith("Z") and "2024" <= t[:4] < "2038" for t in (start, end))
    ):
        raise ValueError("expected a frontend Pod and 2024-2037 UTC Z timestamps")
    params = {
        "namespace": "boutique",
        "pod_name": pod,
        "start_time": start,
        "end_time": end,
        "filter": None,
        "exclude_filter": None,
        "limit": None,
    }
    clock = log_window_preflight.predict(params, mode=mode)
    if clock is None or clock.requested[1] - clock.requested[0] != _SPAN[scope]:
        raise ValueError("expected the exact scope duration and millisecond-aligned absolute endpoints")
    # Express both clocks as [inclusive, exclusive) on a nanosecond timeline.
    left, right = (v * MS + 1 for v in clock.requested)
    first = clock.effective[0] * MS
    past = (clock.effective[1] + 1) * MS
    query = _query(scope, pod)

    def segment(a, b):
        return {"start": str(a), "end": str(b), "direction": "forward", "limit": 1, "query": query}

    return {
        "scope": scope,
        "mode": mode,
        "pod": pod,
        "path": "/loki/api/v1/query_range",
        "metric_at_ns": str(right - 1),
        "probes": [
            {"edge": "left", "only": "tool", "params": segment(first, left)},
            {
                "edge": "right",
                "only": "tool" if right < past else "metric",
                "params": segment(min(right, past), max(right, past)),
            },
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("pod", "start", "end"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--scope", choices=tuple(_SPAN), required=True)
    parser.add_argument("--mode", choices=log_window_preflight.MODES, required=True)
    try:
        spec = plan(**vars(parser.parse_args()))
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(spec, indent=2))


if __name__ == "__main__":
    main()
