"""Preflight the original Service query. Only synthetic tables and local results."""

import json
from copy import deepcopy

import pytest
from test_drift_metadata import _REV
from test_table_columns import _REPAIRED, _SERVICES, _service, _table
from test_table_dispatch import _prefix, _reduced

from triage import drift_repair


def _preview(h, n=1):
    original = deepcopy(h)
    result = drift_repair.preview_all_service_ports(h, issued=n, compacted=False)
    assert h == original and "columns" not in repr(result)
    return result


@pytest.mark.parametrize("field", [None, "metadata.name=frontend"])
@pytest.mark.parametrize("omit", [True, False])
def test_only_replaces_the_two_wrapped_paths_in_original_order(field, omit):
    h = _prefix([_reduced()], [_reduced(), _service(field=field)])
    fn = h[-1]["tool_calls"][1]["function"]
    params = json.loads(fn["arguments"])
    if omit:
        params = {k: v for k, v in params.items() if v is not None}
    fn["arguments"] = raw = " \r\n" + json.dumps(params, indent=2).replace("columns", r"col\u0075mns")
    draft = _preview(h, 3)
    assert draft.summary() == {"state": "ready", "positions": [2]}
    expected = deepcopy(h[-1])
    expected["tool_calls"][1]["function"]["arguments"] = raw.replace(_SERVICES, _REPAIRED)
    assert draft.message == expected
    assert not _preview(h, 1).message and not _preview(h, 2).message
    result = drift_repair.inspect(h, compacted=False)
    assert result["previews"] == [] and result["actions"][0]["check"] == "confirm_all_ports"
    assert not drift_repair.inspect([*h[:-1], draft.message], compacted=False)["actions"]


@pytest.mark.parametrize(
    "options",
    [
        {"pattern": "frontend"},
        {"pattern": " "},
        {"field": "metadata.name"},
        {"field": "null"},
        {"field": "metadata.name=a,b"},
        {"label": "team=demo"},
        {"namespace": None},
        {"namespace": "all.ns"},
    ],
)
def test_unclear_scope_and_any_row_filter_are_held(options):
    h = _prefix([_service(**options)])
    assert not _preview(h).message
    assert not any(
        v["check"] == "confirm_all_ports" for v in drift_repair.inspect(h, compacted=False)["actions"]
    )


@pytest.mark.parametrize(
    "columns",
    [
        _SERVICES.replace("[.spec.ports[].port]", ".spec.ports[].port"),
        _SERVICES.replace("[.spec.selector.app]", ".spec.selector.app"),
        _SERVICES.replace(".metadata.name", ".metadata.namespace"),
        _SERVICES + ",ALSO:.metadata.name",
        _SERVICES + ",ALSO:" + _REV,
        _SERVICES + ",ALSO:.spec.selector.app",
        _REPAIRED,
    ],
)
def test_never_widen_a_valid_path_or_ignore_another_bad_column(columns):
    h = _prefix([_table("services", columns)])
    assert not _preview(h).message


@pytest.mark.parametrize("previous", [True, False])
@pytest.mark.parametrize("value", [None, ""])
def test_canonical_duplicate_with_an_omitted_optional(previous, value):
    peer = _table("services", _REPAIRED, label=value)
    h = _prefix([peer], [_service()]) if previous else _prefix([peer, _service()])
    fn = h[-1]["tool_calls"][-1]["function"]
    params = json.loads(fn["arguments"])
    del params["label_selector"]
    fn["arguments"] = json.dumps(params)
    assert _preview(h, 2).state == "held"


def test_wrong_coordinates_and_untrusted_inputs_never_return_a_private_message():
    h = _prefix([_service()])
    for n in (True, 0, -1, 2, "1"):
        assert not _preview(h, n).message
    assert not drift_repair.preview_all_service_ports(h, issued=1, compacted=True).message
    h[-1]["approval_token"] = "private"
    assert not _preview(h).message
