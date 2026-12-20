"""What a pair of explicit-true / all-other EndpointSlice outputs can actually establish.

Only unfiltered, direct Service-label projections from one visible request.
Count address occurrences. Do not infer route health, distinct endpoints or
a particular missing flag from the != true group.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from triage import (
    decision_drift,
    endpoint_query,
    metadata_projection,
    metadata_receipt,
    query_review,
    tool_retry_context,
)

_TOOL = "kubernetes_jq_query"


@dataclass(frozen=True)
class Groups:
    form: str
    rows: int
    explicit_true: int
    other: int

    def summary(self):
        return {
            "form": self.form,
            "rows": self.rows,
            "explicit_true": self.explicit_true,
            "other": self.other,
            "explicit_false_min": 0,
            "explicit_false_max": self.other,
        }


def _shape(args):
    if (
        not args
        or args.get("kind") != "endpointslices"
        or not decision_drift._namespace(args.get("namespace"))
    ):
        return None
    if args.get("field_selector") or args.get("label_selector") or args["namespace"] == "null":
        return None
    if not query_review._valid_query("jq", {"label_selector": None, "field_selector": None, **args}):
        return None
    expr = args["jq_expr"]
    parsed = metadata_projection._projection(expr, "endpointslices")
    if not parsed:
        return None
    service, whole, name, selected, fields = parsed
    if whole or name or selected or len(fields) != 3:
        return None
    # _projection strips whitespace. Never repair a split comparison
    # token or a broken JSON path in order to recognize the expression.
    if re.search(r"[!=]\s+=|\.\s+\w", endpoint_query._LITERAL.sub("@", expr)):
        return None
    for form, pattern in (
        ("count", "([.endpoints[]?|select(.conditions.readyOPtrue)|.addresses[]]|length)"),
        ("groups", "[.endpoints[]?|select(.conditions.readyOPtrue)|.addresses]"),
    ):
        by_path = {path: key for key, path in fields.items()}
        yes = by_path.get(pattern.replace("OP", "=="))
        no = by_path.get(pattern.replace("OP", "!="))
        if yes and no:
            return form, service, yes, no, fields
    return None


def _size(form, value):
    if form == "count":
        if type(value) is not int or value < 0:
            raise ValueError("invalid address count")
        return value
    if type(value) is not list or not all(
        type(group) is list and group and all(type(address) is str and address.strip() for address in group)
        for group in value
    ):
        raise ValueError("invalid address groups")
    return sum(map(len, value))


def inspect(request, reply):
    """Return only counts from a single linked request and complete visible reply."""
    try:
        fn = request["function"]
        if (
            fn["name"] != _TOOL
            or reply["name"] != _TOOL
            or reply.get("role") != "tool"
            or not isinstance(request["id"], str)
            or not request["id"].strip()
            or request["id"] != reply["tool_call_id"]
            or not tool_retry_context._plain(request, reply)
        ):
            return None
        args = query_review._object(fn["arguments"])
        shape = _shape(args)
        if not shape:
            return None
        form, service, yes, no, fields = shape
        rows = metadata_receipt._rows(args, reply, _TOOL, "discovery.k8s.io/v1", fields, None, False)
        if not rows or any(row[service] is not None and type(row[service]) is not str for row in rows):
            return None
        return Groups(
            form, len(rows), sum(_size(form, r[yes]) for r in rows), sum(_size(form, r[no]) for r in rows)
        )
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError, RecursionError):
        return None
