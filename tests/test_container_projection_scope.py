"""Visible Deployment metadata constrains later snapshots regardless of jq aliases."""

import pytest
from test_table_container_evidence import _BASE, _EXPR, _ONE, _query, _summary


def _later(fields, extras, selector=None, **options):
    expr = _EXPR.replace("containers:", fields + ", containers:")
    rows = [dict(_BASE, name=f"private-{i}", **extra) for i, extra in enumerate(extras)]
    rows[-1]["containers"] = [_ONE]
    return _summary(_query(expr, rows, params={"label_selector": selector}, **options))


@pytest.mark.parametrize(
    "fields,first,bad",
    [
        ("ns:.metadata.namespace", {"ns": "boutique"}, {"ns": "other"}),
        ("other:.metadata.name", {"other": "private-0"}, {"other": "private-0"}),
        ("id:.metadata.uid", {"id": "private-uid"}, {"id": "private-uid"}),
        ("rv:.metadata.resourceVersion", {"rv": "1"}, {"rv": None}),
        ("tags:.metadata.labels", {"tags": {"app": "x"}}, {"tags": {"app": "y"}}),
        ("tags:.metadata.labels", {"tags": {"app": "x"}}, {"tags": {"app": 1}}),
        (
            "tags:.metadata.labels,service:.metadata.labels.app",
            {"tags": {"app": "x"}, "service": "x"},
            {"tags": {"app": "x"}, "service": None},
        ),
        ("tag:.metadata.labels.app", {"tag": "x"}, {"tag": "y"}),
    ],
)
def test_only_out_of_scope_row_claims_one_container_reject_whole_page(fields, first, bad):
    assert _later(fields, [first, bad], "app=x") is None


@pytest.mark.parametrize(
    "selector,labels,accept",
    [
        ("app=x", {"app": "x"}, True),
        ("app=x", None, False),
        ("app!=y", None, True),
        ("app", {}, False),
        ("!app", {}, True),
        ("app in (x,y),tier=api", {"app": "x", "tier": "api"}, True),
        ("app in (x,y),tier=api", {"app": "x", "tier": "batch"}, False),
        ("app notin (x,y)", {"app": "y"}, False),
        ("app=", {"app": ""}, True),
        ("app=", {}, False),
    ],
)
def test_selector_must_agree_with_actual_visible_label_map(selector, labels, accept):
    assert bool(_later("tags:.metadata.labels", [{"tags": labels}], selector)) is accept


def test_aliased_metadata_keeps_a_valid_subset_and_does_not_invent_an_unseen_label():
    page = _later(
        "ns:.metadata.namespace,id:.metadata.uid,rv:.metadata.resourceVersion,tag:.metadata.labels.app",
        [{"ns": "boutique", "id": "private", "rv": "1", "tag": "x"}],
        "app=x,tier=api",
    )
    assert page["no_second"] == 1 and page["with_versions"] and "private" not in str(page)
