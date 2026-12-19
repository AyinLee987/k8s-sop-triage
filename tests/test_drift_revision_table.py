"""Check a one-column escape on the actual slot, never a permission to execute."""

import json
from copy import deepcopy

import pytest
from test_drift_revision_projection import _ALL, _COUNT, _NAME, _REV, _table
from test_log_filter_dispatch import _batch, _request
from test_table_columns import _service
from test_table_dispatch import _prefix

from triage import drift_repair, drift_revision
from triage.revision_projection import ESCAPED_REV


def _preview(h, n=1, compacted=False):
    before = deepcopy(h)
    result = drift_repair.preview_revision_table(h, compacted=compacted, issued=n)
    assert before == h
    assert all(
        s not in repr(result) + repr(result.summary())
        for s in ("private", "sample-ns", "metadata.", "arguments")
    )
    return result


def _compare(h, fn, issued=1):
    return drift_revision.compare(h, issued=issued, replacement=fn, compacted=False)


@pytest.mark.parametrize("pattern", ["", None, "<none>", "private"])
def test_only_the_requested_column_changes_and_its_filter_is_not_cleared(pattern):
    h = _prefix([_service()], [_service()])
    table = _table(_COUNT, _NAME, _REV, _ALL, filter_pattern=pattern, label_selector="tier=private")
    raw = table["function"]["arguments"]
    table["function"]["arguments"] = " \n " + raw.replace('"columns"', r'"col\u0075mns"') + "  "
    h[-1] = _batch(_request(4, "{}", name="other"), table)
    result = _preview(h, 3)
    assert result.summary() == {
        "state": "review_row_filter" if pattern else "confirm_revision_table",
        "issued": 3,
        "position": 2,
        "column": 3,
    }
    original = table["function"]["arguments"]
    assert result.replacement["arguments"] == original.replace(_REV, json.dumps(ESCAPED_REV)[1:-1])
    r = _compare(h, result.replacement, 3)
    assert r["column_edit"] == "escape_revision" and r["changes"] == []
    assert r["confirm"] == (["row_filter"] if pattern else [])
    assert r["before"] == ["metadata_path"] and not r["after"] and not r["peers_changed"]
    assert not _preview(h, 1).replacement and not _preview(h, 2).replacement
    result.replacement.clear()
    assert table["function"]["arguments"] == original and _preview(h, 3).replacement


@pytest.mark.parametrize(
    "damage", ["alias", "position", "selector", "new_null", "omit", "filter", "one_dot", "rewrite", "drop"]
)
def test_eliminating_the_warning_is_not_sufficient(damage):
    h = [_batch(_table(field_selector=None))]
    fn = _preview(h).replacement
    args = json.loads(fn["arguments"])
    if damage == "alias":
        args["columns"] = args["columns"].replace("private-col.1", "OTHER")
    elif damage == "position":
        args["columns"] = ",".join(reversed(args["columns"].split(",")))
    elif damage == "selector":
        args["label_selector"] = "tier=private"
    elif damage == "new_null":
        args["label_selector"] = None
    elif damage == "omit":
        args.pop("field_selector")
    elif damage == "filter":
        args["filter_pattern"] = "private"
    elif damage == "one_dot":
        args["columns"] = args["columns"].replace("\\.", ".", 1)
    elif damage == "drop":
        args["columns"] = ",".join(args["columns"].split(",")[:-1])
    else:
        args["columns"] = args["columns"].replace("revision", "revision-history")
    altered = {**fn, "arguments": json.dumps(args)}
    r = _compare(h, altered)
    assert "column_edit" not in r and r["state"] != "invalid"


def test_json_order_not_a_change_to_an_argument():
    h = [_batch(_table())]
    fn = _preview(h).replacement
    args = dict(reversed(list(json.loads(fn["arguments"]).items())))
    r = _compare(h, {**fn, "arguments": json.dumps(args, indent=2)})
    assert r["column_edit"] == "escape_revision"


@pytest.mark.parametrize("same", [True, False])
def test_collision_with_a_sibling_even_with_omitted_defaults(same):
    h = [_batch(_table())]
    fn = _preview(h).replacement
    peer = _table(label_selector="", filter_pattern=None)
    if not same:
        peer["function"]["arguments"] = json.dumps({**json.loads(fn["arguments"]), "label_selector": None})
    peer["id"] = "other"
    h[0]["tool_calls"].append(peer)
    assert _preview(h).state == "held" and "column_edit" not in _compare(h, fn)


@pytest.mark.parametrize(
    "fields",
    [
        (_REV,),
        (_NAME, _REV, _REV),
        (_NAME, _REV, ESCAPED_REV),
        (_NAME, _REV, ".metadata.labels"),
        (_NAME, _REV.replace("revision", "other")),
        (_NAME, _REV.replace("annotations", "labels")),
        (_NAME, _REV, ".spec.template.spec.containers[1].image"),
    ],
)
def test_no_fallback_on_a_conflicting_or_unrecognized_projection(fields):
    assert _preview([_batch(_table(*fields))]).replacement is None


def test_unverifiable_boundaries_and_ineligible_scopes_never_offer_a_candidate():
    h = [_batch(_table())]
    for n in (True, 1.0, 0, -1, 2):
        assert _preview(h, n).state == "held"
    assert _preview(h, compacted=True).state == "held"
    assert _preview([_batch(_table(_NAME, ESCAPED_REV))]).state == "unchanged"
    assert not _preview([_batch(_table(kind="endpointslices"))]).replacement
    assert not _preview([_batch(_table(namespace="null"))]).replacement
