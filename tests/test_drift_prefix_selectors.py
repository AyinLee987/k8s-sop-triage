"""The two selector failures can be visible together without sharing a comparison."""

import json
from copy import deepcopy

import pytest
from test_decision_selectors import _error
from test_table_columns import _NAME, _PORT, _table
from test_table_literals import _ALL, _FIELD, _PATTERN, table
from test_tool_localization_query import _raw

from scripts import drift_prefix_selectors as s
from triage import decision_drift, table_literals

_CHECK = {"stage": "reply", "field": "field_selector", "issued": 1, "turn": 1, "visible_from": 2}
_DEPLOY = "apps/v1, Resource=deployments"


def _bad(label=None, pattern="null", **options):
    return table(field="null", error=_error(label=label or ""), pattern=pattern, label=label, **options)


def _trace(raw, checks=(_CHECK,)):
    h = raw["messages"]
    before = deepcopy((h, checks))
    pages = s.trace(h, checks)
    assert (h, checks) == before
    text = json.dumps(pages) + "".join(map(s.describe, pages))
    for token in ("private", ".metadata.", "selector:", "archive", "tool_call_id", "Resource="):
        assert token not in text
    return pages


def test_parallel_different_kinds_retain_filter_changes_and_cannot_be_paired_by_order():
    left = _bad(label="null")
    right = table(kind="deployments", field="null", pattern="null", error=_error(resource=_DEPLOY))
    raw = _raw(
        [left, right],
        [table("private-a", "private-b"), table("private-x", kind="deployments", expr=".spec.replicas")],
    )
    h = raw["messages"]
    checks = decision_drift.locate(h, compacted=False)["selector_checks"]
    assert not s.trace(h[:6], checks)
    for _ in range(2):
        a, b = _trace(raw, checks)
        assert a == {
            "prior_issued": 1,
            "prior_turn": 1,
            "prior_visible_from": 2,
            "turn": 2,
            "visible_from": 3,
            "issued": 3,
            "count": 2,
            "cleared": _ALL,
            "same_columns": True,
            "matching_rows": 0,
        }
        assert b == dict(
            a,
            prior_issued=2,
            issued=4,
            count=1,
            cleared=[_FIELD, _PATTERN],
            same_columns=False,
            matching_rows=None,
        )
        assert "0 行含小写 null" in s.describe(a) and "标签" in s.describe(a)
        assert "无法按原列对照" in s.describe(b) and "行含" not in s.describe(b)
        h[3:5] = reversed(h[3:5])
        h[6:8] = reversed(h[6:8])


def test_eligible_prefix_and_archive_controls_agree_with_identity_mapping():
    raw = _raw([_bad(label="null")], [table("private-null", "NULL", "nullable")])
    [page] = _trace(raw)
    [control] = table_literals.inspect(raw)["rows"][0]["comparisons"]
    assert page["matching_rows"] == 2
    assert control["call"] == page["issued"]
    assert all(page[k] == value for k, value in control.items() if k != "call")


@pytest.mark.parametrize(
    "change",
    [{"stage": "draft"}, {"field": "label_selector"}, {"visible_from": 3}, {"turn": True}, {"issued": 2}],
)
def test_exact_receipt_is_required_even_when_diagnostic_would_match(change):
    assert not _trace(_raw([_bad()], [table("private")]), [dict(_CHECK, **change)])


@pytest.mark.parametrize(
    "call",
    [
        _bad(namespace="other"),
        _bad(pattern="private"),
        table(field="metadata.name", error=_error("metadata.name")),
        table(field="null", label="null", error=_error()),
        table(field="null", error=_error(resource=_DEPLOY)),
        table(field="null", error="invalid selector"),
        table(field="null", error=_error(), header="N"),
        table(field="null", error=_error(), notes=["private"]),
    ],
)
def test_recheck_resource_fields_and_original_diagnostic_even_with_a_supplied_position(call):
    assert not _trace(_raw([call], [table("private")]))


@pytest.mark.parametrize(
    "page",
    [
        table(),
        table("private", namespace="other"),
        table("private", kind="services"),
        table("private", label="other"),
        table("private", field="null"),
        table("private", pattern="null"),
        table("private", header="WRONG"),
        table("private", notes=["private"]),
        table("private", count=True),
        table("private", error="private"),
        _table("pods", _PORT, count=1),
    ],
)
def test_irrelevant_or_contradictory_result_cannot_be_a_page(page):
    assert not _trace(_raw([_bad()], [page]))


@pytest.mark.parametrize("index", [3, 5])
@pytest.mark.parametrize("kind", ["echo", "status", "extra", "tool"])
def test_corrupt_original_or_later_envelope(index, kind):
    raw = _raw([_bad()], [table("private")])
    row = raw["messages"][index]
    if kind == "echo":
        row["content"] = row["content"].replace("boutique", "other", 1)
    elif kind == "status":
        row["status"] = "error"
    elif kind == "extra":
        row["data"] = "private"
    else:
        row["name"] = "other"
    assert not _trace(raw)


def test_defaults_are_used_only_after_binding_the_original_arguments():
    prior = _bad()
    page = table("private")
    for field in ("field_selector", "filter_pattern", "label_selector"):
        del page["result"]["params"][field]
    del prior["result"]["params"]["label_selector"]
    [item] = _trace(_raw([prior], [page]))
    assert item["cleared"] == [_FIELD, _PATTERN]
    body = json.loads(page["result"]["data"])
    body["scope"]["label_selector"] = "null"
    page["result"]["data"] = json.dumps(body)
    assert not _trace(_raw([prior], [page]))


def test_unrelated_pages_and_delayed_replies_do_not_establish_a_comparison():
    raw = _raw([table("private")], [_bad(), table("private")], [table("private")])
    check = dict(_CHECK, turn=2, issued=2, visible_from=3)
    [page] = _trace(raw, [check])
    assert page["issued"] == 4
    h = raw["messages"]
    h[5], h[7] = h[7], h[5]
    assert not _trace(raw, [dict(check, visible_from=4)])


def test_preserved_pattern_or_embedded_line_break_cannot_drive_a_new_row_count():
    raw = _raw([_bad()], [table("private-null", pattern="null"), table("private\nnull")])
    a, b = _trace(raw)
    assert a["cleared"] == [_FIELD] and a["matching_rows"] is None
    assert b["cleared"] == [_FIELD, _PATTERN] and b["matching_rows"] is None


def test_one_page_can_have_multiple_sources_but_keeps_their_original_issues_separate():
    raw = _raw([_bad(), _bad(label="null")], [table("private")])
    a, b = _trace(raw, [_CHECK, dict(_CHECK, issued=2)])
    assert [(r["prior_issued"], r["issued"]) for r in (a, b)] == [(1, 3), (2, 3)]
    assert a["cleared"] == [_FIELD, _PATTERN] and b["cleared"] == _ALL


def test_selector_receipt_can_coexist_with_a_column_draft_problem():
    prior = _table("pods", _NAME + "," + _PORT, field="null", error=_error())
    raw = _raw([prior], [table("private")])
    report = decision_drift.locate(raw["messages"], compacted=False)
    [action] = decision_drift.first_verified(report)
    assert action["selector"] == "literal_null" and action["problems"]
    [item] = _trace(raw, report["selector_checks"])
    assert not item["same_columns"]
