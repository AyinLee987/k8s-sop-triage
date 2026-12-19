"""A different name is sufficient to rule out one link, not to diagnose a new error."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_name_links import _CASES, _pairs, _sample
from test_drift_scope_changes import _changes, _fresh, _selected
from test_drift_step_links import _linked
from test_drift_step_stream import _line
from test_table_columns import _REPAIRED, _service, _table
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw

from scripts import drift_proposal_scope
from triage.drift_scope_changes import _explicit_name


def _all_paths(h, expected):
    before = deepcopy(h)
    assert _pairs(drift_proposal_scope.inspect(h)) == expected
    actor = _fresh(h)
    seen = []
    for end, m in enumerate(h):
        if end <= 2 or m["role"] != "assistant" or not m.get("tool_calls"):
            continue
        # No result in this batch, and no future draft, is sent to either reader.
        prefix = h[: end + 1]
        model = _selected(actor, prefix, end)
        actual = _changes(actor, prefix[:-1], model)
        [standalone] = _linked(_line(prefix, "tools"))
        assert actual and actual["links"] == standalone["links"]
        for item in actual["links"]:
            assert all(term not in repr(item) for term in ("cart-a", "cart-b", "metadata.name", "private"))
            seen.append((item["source"]["issued"], item["current"]["issued"]))
    assert sorted(seen) == sorted(expected)
    assert h == before


@pytest.mark.parametrize("resource", ["services", "replicasets"])
@pytest.mark.parametrize("op", ["=", "=="])
@pytest.mark.parametrize("sources,batches,expected", _CASES)
def test_only_matching_sources_keep_the_first_eligible_peers(resource, op, sources, batches, expected):
    h = _sample(resource, sources, batches, op)
    _all_paths(h, expected)
    if len(sources) > 1:
        h[3:5] = reversed(h[3:5])
        _all_paths(h, expected)


@pytest.mark.parametrize(
    "field",
    [
        None,
        "",
        "null",
        "metadata.name!=cart-a",
        "metadata.name=cart-a",
        "metadata.name==cart-a",
        "metadata.name=cart-b,metadata.namespace=boutique",
        "metadata.name=cart-b ",
        "metadata.name=Cart-B",
        "metadata.name=cart.b",
        "metadata.name==",
        "metadata.name=-bad",
        "metadata.name=cart-b-",
        "metadata.name=cart--b..",
        "metadata.name===cart-b",
        "spec.name=cart-b",
        "metadata.name=" + "c" * 64,
        " metadata.name=cart-b",
    ],
)
def test_unknown_or_equal_scope_still_competes_with_later_identical_read(field):
    a = "metadata.name=cart-a"
    h = _raw([_service(field=a)], [_reduced(field=field)], [_table("services", _REPAIRED, field=a)])[
        "messages"
    ]
    _all_paths(h, ((1, 2),))


def test_literal_null_and_uncertain_label_scope():
    a = "metadata.name=cart-a"
    b = "metadata.name=null"
    for label, position in ((None, 3), ("app=cart", 2)):
        h = _raw([_service(field=a)], [_reduced(field=b, label=label)], [_reduced(field=a)])["messages"]
        _all_paths(h, ((1, position),))


def test_unnamed_source_and_explicit_source_must_not_share_a_cached_set():
    h = _raw(
        [_service(), _service(field="metadata.name=cart-a")],
        [_reduced(field="metadata.name=cart-b")],
        [_reduced(field="metadata.name=cart-a")],
    )["messages"]
    _all_paths(h, ((1, 3), (2, 4)))


def test_jq_equalities_and_broken_source_are_not_proof_of_disjoint_names():
    a = "metadata.name==cart-a"
    other = _page([_ROW], '.items[]|select(.metadata.name=="cart-b")|{n:.metadata.name}')
    h = _raw([_origin(names=("cart-a",), field=a)], [other], [_page([_ROW])])["messages"]
    _all_paths(h, ((1, 2),))
    other["result"]["params"]["field_selector"] = "metadata.name=cart-b"
    h = _raw([_origin(names=("cart-a",), field=a)], [other], [_page([_ROW])])["messages"]
    _all_paths(h, ((1, 3),))
    fn = h[2]["tool_calls"][0]["function"]
    assert _explicit_name(fn) == "cart-a"
    fn["arguments"] = fn["arguments"].replace(json.dumps(a), a)
    assert _explicit_name(fn) is None
