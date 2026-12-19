"""A bound reply may still contradict the requested namespace in its projected rows."""

import pytest
from test_drift_metadata_followup import _DIRECT as LABEL
from test_drift_metadata_followup import _ENTRY, _first, query
from test_drift_metadata_rows import _DIRECT, _MAP, _ROW, _origin, _page
from test_tool_localization_query import _raw

from scripts import drift_metadata_first as first
from scripts import drift_prefix_metadata as pages
from triage import decision_drift


@pytest.mark.parametrize("ns", ["boutique", "elsewhere", None, True, 1, ""])
@pytest.mark.parametrize("kind", ["revision", "map", "service", "anonymous"])
def test_entire_page_must_agree_with_each_direct_namespace_column(ns, kind):
    expr = {
        "revision": _DIRECT,
        "map": _MAP,
        "service": LABEL,
        "anonymous": LABEL.replace("name: .metadata.name, ", ""),
    }[kind]
    expr = expr.replace("{", "{from_api:.metadata.namespace,other:.metadata.namespace,", 1)
    if kind in ("revision", "map"):
        origin = _origin()
        row = dict(_ROW)
        if kind == "map":
            row["r"] = {"deployment.kubernetes.io/revision": "1"}

        def read(rows):
            return _page(rows, expr)

        extra = dict(row, n="private-other")
    else:
        origin = _first()
        row = dict(_ENTRY)
        extra = dict(row, name="private-other")
        if kind == "anonymous":
            row.pop("name")
            extra.pop("name")

        def read(rows):
            return query(expr, rows)

    rows = [dict(row, from_api="boutique", other="boutique"), dict(extra, from_api="boutique", other=ns)]
    raw = _raw([origin], [read(rows)])
    history = raw["messages"]
    checks = decision_drift.first_verified(decision_drift.locate(history, compacted=False))
    [peer] = first.queries(history, checks)
    assert peer["state"] == "nonempty"
    [record] = first.audit(history, raw["tool_calls"])
    assert (
        bool(pages.trace(history, checks))
        == ("values" in peer)
        == bool(record["first_values"])
        == (ns == "boutique")
    )
