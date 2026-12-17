"""Observe port changes across verified pairs without retaining the private observations."""

from copy import deepcopy
from itertools import product

import pytest
from test_caller_comparison import _pages
from test_endpoint_overlap_review import _exchange
from test_port_recheck import _END, _again, _check
from test_service_decision import _batch

from triage import caller_comparison


def _pair(tag, service_step=0, slice_step=0, *, wrapped=False, edit=None, no_name=False):
    slices, service, rows = _pages(wrapped=wrapped)
    spec = service[1]["results"][0]
    spec["ports"][0]["targetPort"] += service_step
    rows[1]["slicePorts"][0]["port"] += slice_step
    if edit:
        edit(spec, rows)
    if no_name:
        params = slices[0]
        params["jq_expr"] = params["jq_expr"].replace("sliceName:.metadata.name,", "")
        for row in rows:
            del row["sliceName"]
    return _batch(_exchange(*slices, "slice-" + tag)[:2], _exchange(*service, "service-" + tag)[:2])


def _last(*batches):
    return _check([msg for batch in batches for msg in batch] + [_END])["last"]


@pytest.mark.parametrize("first,second", list(product(product((1, 2), repeat=2), repeat=2)))
@pytest.mark.parametrize("wrapped", [False, True])
def test_changes_when_both_observations_disagree_with_reference(first, second, wrapped):
    initial = _pair("first", *first, wrapped=wrapped)
    latest = _pair("last", *second, wrapped=wrapped)
    before = caller_comparison.compare(initial, issued=1)
    last = _last(initial, latest)
    assert before["mapping_differs"] is last["comparison"]["mapping_differs"] is True
    assert last["changes_from_first"] == {
        "agreement_changed": (first[0] == first[1]) != (second[0] == second[1]),
        "target_port_changed": first[0] != second[0],
        "target_tuple_changed": first[0] != second[0],
        "slice_names_changed": False,
        "slice_ports_changed": first[1] != second[1],
    }


@pytest.mark.parametrize("side", ["service", "slice", "both"])
@pytest.mark.parametrize("field,value", [("name", "other-port"), ("protocol", "UDP")])
def test_port_identity_is_distinct_from_number_and_verdict(side, field, value):
    def edit(spec, rows):
        if side != "slice":
            spec["ports"][0][field] = value
        if side != "service":
            rows[1]["slicePorts"][0][field] = value

    changes = _last(_pair("first"), _pair("last", edit=edit))["changes_from_first"]
    assert changes == {
        "agreement_changed": side != "both",
        "target_port_changed": False,
        "target_tuple_changed": side != "slice",
        "slice_names_changed": False,
        "slice_ports_changed": side != "service",
    }


@pytest.mark.parametrize("before,after", [(True, False), (False, True), (True, True)])
def test_no_witness_makes_agreement_incomparable_without_hiding_observed_port_changes(before, after):
    def unknown(spec, rows):
        rows[1]["members"][0]["ready"] = None

    first = _pair("first", edit=unknown if before else None)
    second = _pair("last", 1, 1, edit=unknown if after else None)
    changes = _last(first, second)["changes_from_first"]
    assert changes["agreement_changed"] is None
    assert changes["target_port_changed"] and changes["slice_ports_changed"]


@pytest.mark.parametrize("wrapped", [True, False])
@pytest.mark.parametrize("no_name", [True, False])
def test_cannot_pair_different_or_missing_names_by_row_order(no_name, wrapped):
    def rename(spec, rows):
        rows[1]["sliceName"] = "private-replacement"

    last = _last(
        _pair("first", wrapped=wrapped, no_name=no_name),
        _pair("last", 1, 1, wrapped=wrapped, no_name=no_name, edit=rename),
    )
    assert last["comparison"]["state"] == "matched"
    changes = last["changes_from_first"]
    assert changes["slice_names_changed"] is (None if no_name else True)
    assert changes["slice_ports_changed"] is None
    assert changes["target_port_changed"] is True


@pytest.mark.parametrize("swap", [True, False])
@pytest.mark.parametrize("wrapped", [True, False])
def test_named_slices_do_not_depend_on_member_count_or_order_and_detect_redistribution(swap, wrapped):
    def two(spec, rows):
        a, b = rows[1:]
        a["slicePorts"].append({"name": "other", "protocol": "TCP", "port": 4040})
        b.update(svc=a["svc"], slicePorts=deepcopy(a["slicePorts"]))
        b["slicePorts"][0]["port"] += 1

    def edit(spec, rows):
        two(spec, rows)
        a, b = rows[1:]
        if swap:
            a["slicePorts"], b["slicePorts"] = b["slicePorts"], a["slicePorts"]
        a["members"].append(deepcopy(a["members"][0]))
        b["slicePorts"].reverse()
        rows.reverse()

    first = _pair("first", edit=two, wrapped=wrapped)
    latest = _pair("last", edit=edit, wrapped=wrapped)
    last = _last(first, latest)
    assert last["comparison"]["state"] == "mixed"
    changes = last["changes_from_first"]
    assert changes["slice_names_changed"] is False and changes["slice_ports_changed"] is swap
    assert changes["agreement_changed"] is False


@pytest.mark.parametrize("case", ["return", "public", "selector", "peer"])
def test_relative_to_first_not_intermediate_reference_or_unrelated_changes(case):
    def edit(spec, rows):
        if case == "public":
            spec["ports"][0]["port"] += 1
        if case == "selector":
            spec["selector"]["app"] = "cartservice"
        if case == "peer":
            rows[0]["sliceName"] = "private-other"

    last = _last(_pair("first"), _pair("middle", 1, 1), _pair("last", edit=edit))
    assert last["comparison"]["mapping_differs"] is (case == "public")
    assert last["comparison"]["selector_differs"] is (case == "selector")
    assert all(v is False for v in last["changes_from_first"].values())


@pytest.mark.parametrize(
    "args,kwargs",
    [
        (("slice",), {}),
        (("service", "slice", "other"), {}),
        (("service", "slice", "service"), {}),
        ((), {"damaged": "bad"}),
        ((), {"damaged": "repeat"}),
    ],
)
def test_no_difference_report_after_incomplete_or_ambiguous_attempt(args, kwargs):
    last = _last(_pair("first"), _pair("middle", 1, 1), _again(*args, **kwargs))
    assert last["comparison"] is None and "changes_from_first" not in last
