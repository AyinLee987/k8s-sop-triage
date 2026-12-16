"""Supplement the historical Service report with narrowly verified field variants.

Use only on already bound request/reply pairs. The normal review stays unchanged.
No historical jq is executed, including any management metadata expressions.
"""

from __future__ import annotations

import re

from triage import endpoint_query as jq
from triage import service_projection as sp

_MANAGED = "[.metadata.managedFields[]?|{manager,operation,time,fieldsV1:(.fieldsV1|keys)}]"


def _fields(fields):
    """Accept renamings only at their own level, before checking the canonical source paths."""
    mapping = {"sel": "selector", "port": "ports"}
    normalized = {mapping.get(k, k): path for k, path in fields.items()}
    jq._require(len(normalized) == len(fields))
    jq._require(normalized.get("name") == ".metadata.name" and normalized.get("selector") == ".spec.selector")
    reasons = []
    if "sel" in fields:
        reasons.append("selector_alias")
    if "port" in fields:
        jq._require(fields["port"] == ".spec.ports")
        reasons.append("ports_alias")
    if fields.get("type") == ".type":
        normalized.pop("type")
        reasons.append("null_type")
    if "managedFields" in fields:
        jq._require(normalized.pop("managedFields") == _MANAGED)
        jq._require(normalized.pop("resourceVersion", None) == ".metadata.resourceVersion")
        reasons.append("management_metadata")
    part = re.fullmatch(r"\[\.spec\.ports\[\]\??\|(\{.*\})\]", fields.get("ports", ""))
    if part:
        keys = jq._fields(part[1], shorthand=True)
        if "target" in keys:
            jq._require("targetPort" not in keys and keys.pop("target") == ".targetPort")
            keys["targetPort"] = ".targetPort"
            normalized.pop("ports")
            sp._columns(normalized)
            return sp._port_columns(keys), [*reasons, "target_alias"]
    jq._require(reasons)
    return sp._columns(normalized), reasons


def _row(source, reasons):
    if "null_type" in reasons:
        jq._require(source["type"] is None)
    if "management_metadata" in reasons:
        entries = source["managedFields"]
        jq._require(isinstance(entries, list))
        for entry in entries:
            jq._require(
                isinstance(entry, dict) and entry.keys() == {"manager", "operation", "time", "fieldsV1"}
            )
            keys = entry["fieldsV1"]
            jq._require(isinstance(keys, list) and all(isinstance(k, str) for k in keys))
    row = {"name": source["name"], "selector": source["sel" if "selector_alias" in reasons else "selector"]}
    key = "port" if "ports_alias" in reasons else "ports"
    if key in source:
        row["ports"] = source[key]
    if "target_alias" in reasons:
        jq._require(isinstance(source["ports"], list))
        row["ports"] = []
        for port in source["ports"]:
            jq._require(isinstance(port, dict) and "target" in port and "targetPort" not in port)
            row["ports"].append({("targetPort" if k == "target" else k): v for k, v in port.items()})
    return row


def assess(params, data):
    """Keep the standard state and identify the basis of any supplemental observation."""
    state, view = sp.assess(params, data)
    if state not in ("unsupported", "missing_pair"):
        return state, view, []
    try:
        shape, filtered = sp._projection(params["jq_expr"])
        selected, reasons = _fields(shape.fields)
        allowed, single = sp._allowed_names(params, filtered)
        rows = [_row(row, reasons) for row in jq._rows(shape, data)]
        _, view = sp._check_rows(rows, selected, allowed, single, filtered, data["total_items_processed"])
    except (ValueError, RecursionError):
        return state, None, []
    return state, view, reasons if view else []
