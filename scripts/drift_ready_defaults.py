"""Count co-occurring text only in frozen tool arguments. Never evaluate it or rate a decision."""

from __future__ import annotations

import json
import re
from collections import Counter

from scripts import redecision
from triage import endpoint_query, query_review
from triage.redecision import require

_KINDS = {k + group for k in ("endpointslice", "endpointslices") for group in ("", ".discovery.k8s.io")}
_KEYS = (
    "calls",
    "jq",
    "jq_unreadable",
    "other_jq",
    "slice_jq",
    "ready_text",
    "fallback_text",
    "both",
    "true_text",
    "false_text",
    "direct_true",
    "list_fallback",
)


def _list_fallback(expr):
    """Recognize one array fallback and a separate, direct member field within a supported shape."""
    try:
        shape = endpoint_query._projection(expr)
        return bool(
            shape.endpoint_key
            and shape.fields[shape.endpoint_key].startswith("[(.endpoints//[])[]|")
            and ".conditions.ready" in shape.endpoint_fields.values()
            and endpoint_query._compact(expr).count("//") == 1
        )
    except (ValueError, RecursionError):
        return False


def count(history):
    """This is a broad spelling screen. Quoted text, other fields and comments may match."""
    stats = Counter(dict.fromkeys(_KEYS, 0))
    for message in history:
        if message["role"] != "assistant":
            continue
        for call in message.get("tool_calls") or ():
            stats["calls"] += 1
            fn = call["function"]
            if fn["name"] != "kubernetes_jq_query":
                continue
            stats["jq"] += 1
            args = query_review._object(fn["arguments"])
            if (
                not args
                or type(args.get("kind")) is not str
                or not args["kind"].strip()
                or type(args.get("jq_expr")) is not str
                or not args["jq_expr"].strip()
            ):
                stats["jq_unreadable"] += 1
                continue
            if args["kind"].strip().lower() not in _KINDS:
                stats["other_jq"] += 1
                continue
            stats["slice_jq"] += 1
            expr = args["jq_expr"]
            ready = "ready" in expr.lower()
            alternative = "//" in expr
            stats["ready_text"] += int(ready)
            stats["fallback_text"] += int(alternative)
            stats["both"] += int(ready and alternative)
            stats["list_fallback"] += int(ready and alternative and _list_fallback(expr))
            stats["true_text"] += int(bool(re.search(r"//\s*true\b", expr)))
            stats["false_text"] += int(bool(re.search(r"//\s*false\b", expr)))
            stats["direct_true"] += int(bool(re.search(r"\.conditions\s*\.ready\s*//\s*true\b", expr)))
    require(stats["jq"] == stats["jq_unreadable"] + stats["other_jq"] + stats["slice_jq"])
    return stats


def collect():
    calls = Counter()
    runs = Counter()
    for _, history, archive in redecision.histories():
        row = count(history)
        require(row["calls"] == len(archive))
        calls.update(row)
        runs.update({key: int(value > 0) for key, value in row.items()})
    require(runs["calls"] == len(redecision.trajectory_cost.FILES) and calls["calls"] == 898)
    return {"requests": calls, "investigations": runs}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True))
    except Exception:  # noqa: BLE001 - no transcript in errors
        raise SystemExit("Could not verify the request totals.") from None
