"""Distinguish an unsupported projection from known fields outside the original top-level map."""

from __future__ import annotations

from triage import metadata_projection as checks
from triage import query_review
from triage.redecision import require


def projection(args):
    """What the request projects. Never infer the returned values or the author's intention."""
    try:
        kind = args["kind"]
        require(kind in checks._TARGETS)
        expanded = {"field_selector": None, "label_selector": None, **args}
        require(query_review._valid_query("jq", expanded))
        expr = args["jq_expr"]
        if shape := checks._projection(expr, kind):
            _, whole, _, selected, _ = shape
            return {"target": "map" if whole else "key", "selected": selected}
        return checks._other(expr, kind)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {"target": "unknown"}
