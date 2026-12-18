"""Only pages in the same complete result can contribute caller-specific ports."""

from copy import deepcopy

import pytest
from test_cart_slice_fields import _PATHS, _decision, _packet
from test_endpoint_overlap_review import _exchange

from scripts import caller_page_dispatch as trial
from triage import (
    endpoint_evidence,
    field_evidence,
    service_requirements,
    service_targets,
)


def _observe(params, data, name):
    assistant, reply, _ = _exchange(params, data, "test")
    req = assistant["tool_calls"][0]
    return (
        field_evidence.caller_ports(req, reply),
        service_targets.assess(params, data, [], 2),
        service_requirements._page({"call": 2, "turn": 1, "visible_from": 2}, (params, data), []),
        endpoint_evidence.summarize(params, data, address_states=True),
        _decision(params, data, name),
    )


@pytest.mark.parametrize("reason,name", _PATHS)
@pytest.mark.parametrize("mode", trial.caller._MODES)
@pytest.mark.parametrize("layout", ["first", "second", "three"])
def test_no_extra_read_just_because_the_target_moved_pages(reason, name, mode, layout):
    params, data, rows = _packet(reason, name, mode, True)
    baseline = _observe(params, data, name)
    pages = trial._pages(rows, layout) if layout != "three" else [[row] for row in rows]
    new = {**data, "results": pages, "matches_found": len(pages)}
    saved = deepcopy((params, new))
    out = _observe(params, new, name)
    assert (params, new) == saved and out == baseline
    assert out[0] == {"state": "complete", "scope": "caller_slices", "rows": 1, "populated": 1}
    assert out[1]["state"] == "checked" and out[3]
    for sibling in (rows[0], rows[2]):
        assert _decision(params, new, sibling["svc"])["selected"] == ["slice"]


@pytest.mark.parametrize("layout", ["first", "second"])
@pytest.mark.parametrize(
    "damage",
    [
        "peer_field",
        "missing_field",
        "wrong_target",
        "duplicate",
        "name",
        "lost",
        "count",
        "type",
        "wrapper",
        "notes",
        "error",
        "bad_nested",
        "extra",
    ],
)
def test_bad_sibling_cannot_suppress_needed_read(layout, damage):
    reason, name = _PATHS[0]
    params, data, rows = _packet(reason, name, "aligned", True)
    peer = rows[-1] if layout == "first" else rows[0]
    pages = trial._pages(rows, layout)
    new = {**data, "results": pages, "matches_found": 2}
    if damage == "peer_field":
        peer["slicePorts"] = rows[1]["slicePorts"]
    if damage == "missing_field":
        del rows[1]["slicePorts"]
    if damage == "wrong_target":
        rows[1]["svc"] = peer["svc"]
    if damage == "duplicate":
        peer["sliceName"] = rows[1]["sliceName"]
    if damage == "name":
        peer["sliceName"] = "broken/name"
    if damage == "lost":
        pages[1 if layout == "first" else 0] = []
    if damage == "count":
        new["matches_found"] = 3
    if damage == "type":
        new["total_items_processed"] = True
    if damage == "wrapper":
        pages[0] = pages[0][0]
    if damage == "notes":
        new["notes"] = ["partial"]
    if damage == "error":
        new["stderr"] = "timeout"
    if damage == "bad_nested":
        peer["members"][0]["ports"] = [80]
    if damage == "extra":
        pages[1].append(peer)
    out = _observe(params, new, name)
    assert out[0] == {"state": "unverified"} and out[1]["state"] != "checked" and out[3] is None
    assert out[4]["selected"] == ["slice"] and out[4]["slice_basis"] is None


@pytest.mark.parametrize("damage", ["order", "count", "missing", "error", "scope"])
def test_fixed_runner_requires_original_page_boundaries_and_fields(damage):
    reason, name = _PATHS[0]
    _, objects = trial.lab._world(name, "aligned", 3)
    pages = trial._pages(objects, "second")
    _, data, rows = _packet(reason, name, "aligned", True)
    data.update(matches_found=2, results=trial._pages(rows, "second"))
    trial._check(data, 2, pages, name)
    if damage == "order":
        data["results"].reverse()
    if damage == "count":
        data["matches_found"] = True
    if damage == "missing":
        del rows[1]["slicePorts"]
    if damage == "error":
        data["stderr"] = "failure"
    if damage == "scope":
        rows[2]["slicePorts"] = rows[1]["slicePorts"]
    with pytest.raises(ValueError):
        trial._check(data, 2, pages, name)
