"""Frozen receipt probes, including impossible rows without an output name."""

from collections import Counter

from test_decision_ports import _selector
from test_drift_metadata_rows import _origin, _page
from test_tool_localization_query import _raw

from scripts import drift_prefix_metadata, revision_name_controls
from triage import decision_drift, query_preflight


def _probe(*, total=1):
    for args, objects, expected, same in revision_name_controls.cases():
        if not objects:
            continue
        expr = args["jq_expr"]
        field = args["field_selector"]
        named = "n:.metadata.name" in expr
        row = {"r": {"deployment.kubernetes.io/revision": "8"} if expr.endswith(".annotations}") else "8"}
        if named:
            row["n"] = "cart-blue"
        # Force a nonempty reply even for an impossible combination.
        page = _selector(_page([row], expr, total=total), "field_selector", field, field)
        h = _raw([_origin(names=("cart-blue",), field=field)], [page])["messages"]
        yield h, named, same


def _effects(total=1):
    counts = Counter()
    for h, named, same in _probe(total=total):
        record = decision_drift.locate(h, compacted=False)
        assert record and len(record["metadata_checks"]) == 1
        event = query_preflight.risk(h[4]["tool_calls"][0], 2, 2)
        pages = drift_prefix_metadata.trace(h, record["metadata_checks"])
        if pages:
            counts["same" if same else "named_conflict" if named else "anonymous_conflict"] += 1
        if event:
            counts["same_warning" if same else "conflict_warning"] += 1
    return counts


def test_fixed_population_and_scope_of_inputs():
    cases = list(revision_name_controls.cases())
    assert len(cases) == 32 and sum(bool(rows) for _, rows, _, _ in cases) == 16
    assert sum(bool(out) for _, _, out, _ in cases) == 8
    assert not any(out for _, _, out, same in cases if not same)
    assert len(list(_probe())) == 16


def test_compatible_rows_survive_and_all_singleton_conflicts_are_untrusted():
    assert _effects() == {"same": 8, "conflict_warning": 8}
    assert _effects(2) == {"conflict_warning": 8}
