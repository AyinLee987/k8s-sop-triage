"""Synthetic table and jq messages only. No archive, query execution or later turns required."""

from copy import deepcopy

import pytest
from test_table_container_evidence import _BASE, _EXPR, _ONE, _SUMMARY, _TWO, _query
from test_table_container_retry import _MOVED, _ORIGINAL, _deployment, _failed
from test_tool_localization_query import _raw

from scripts import drift_prefix_containers as containers
from triage import container_projection as cp
from triage import decision_columns

_CHECK = {"turn": 1, "issued": 1, "visible_from": 2, "column": 3}


def _trace(messages, checks=(_CHECK,)):
    before = deepcopy((messages, checks))
    pages = containers.trace(messages, checks)
    assert (messages, checks) == before
    text = str(pages) + "".join(containers.describe(page) for page in pages)
    for marker in ("private", "metadata.", "SYNTH", "jq_expr", "archive", "selector", "tool_call_id"):
        assert marker not in text
    return pages


def test_only_after_receipt_and_never_from_a_parallel_or_earlier_page():
    messages = _raw([_query()], [_failed(), _query()], [_query()])["messages"]
    check = dict(_CHECK, turn=2, issued=2, visible_from=3)
    assert not _trace(messages[:-2], [check])
    [page] = _trace(messages, [check])
    assert page == {
        "prior_turn": 2,
        "prior_issued": 2,
        "prior_visible_from": 3,
        "turn": 3,
        "issued": 4,
        "visible_from": 4,
        **_SUMMARY,
    }
    note = containers.describe(page)
    assert "第 4 轮看到 #4" in note and "第二项有镜像 1 个" in note and "不能指认" in note


def test_even_a_later_turn_is_parallel_if_the_origin_reply_arrived_after_dispatch():
    messages = _raw([_failed()], [_query()])["messages"]
    messages[3], messages[4] = messages[4], messages[3]
    assert not _trace(messages, [dict(_CHECK, visible_from=3)])


def test_parallel_sources_and_reversed_replies_use_issued_positions_and_individual_counts():
    one = _query(rows=[dict(_BASE, containers=[_ONE])])
    messages = _raw([_failed(), _failed()], [_query(), one])["messages"]
    checks = [dict(_CHECK, issued=2), _CHECK]
    pages = _trace(messages, checks)
    assert [(p["prior_issued"], p["issued"], p["no_second"]) for p in pages] == [
        (1, 3, 0),
        (2, 3, 0),
        (1, 4, 1),
        (2, 4, 1),
    ]
    messages[3:5] = reversed(messages[3:5])
    messages[6:8] = reversed(messages[6:8])
    assert _trace(messages, checks) == pages
    assert _trace(messages, [_CHECK]) == [pages[0], pages[2]]
    messages[3]["status"] = "error"
    assert _trace(messages, checks) == [pages[1], pages[3]]


def test_guarded_unknown_empty_page_and_missing_second_image_stay_distinct():
    unknown = {
        "deployment": "private-object",
        "namespace": "boutique",
        "uid": "private-uid",
        "resourceVersion": "private-version",
        "containers": None,
    }
    sparse = dict(_BASE, containers=[_ONE, dict(_TWO, image=None)])
    raw = _raw([_failed()], [_query(cp.ORDERED, [unknown])], [_query(rows=[])], [_query(rows=[sparse])])
    first, empty, last = _trace(raw["messages"])
    assert first["with_versions"] and first["unknown_array"] == 1 and first["no_second"] == 0
    assert empty["objects"] == empty["no_second"] == 0 and "空列表" in containers.describe(empty)
    assert last["second_missing_image"] == 1 and last["second_visible"] == 0
    assert "列表未知 1 个" in containers.describe(first)
    assert "第二项缺少镜像 1 个" in containers.describe(last)


def test_same_explicit_selectors_and_matching_name_are_supported():
    field = "metadata.name=private-deploy"
    source = _failed(field=field, label="tier=private", pattern="")
    query = _query(params={"field_selector": field, "label_selector": "tier=private"})
    [page] = _trace(_raw([source], [query])["messages"])
    assert page["objects"] == 1


def test_column_number_must_match_the_verified_projection_even_with_a_different_alias():
    messages = _raw([_failed(columns=_MOVED)], [_query()])["messages"]
    checks = list(decision_columns.container_receipts(messages[:4]))
    assert checks == [dict(_CHECK, column=1)]
    assert not _trace(messages, [_CHECK])
    [page] = _trace(messages, checks)
    assert page["second_visible"] == 1


@pytest.mark.parametrize(
    "source,query",
    [
        (_deployment(count=1), _query()),
        (_failed(columns=_ORIGINAL.replace("containers[1]", "initContainers[1]")), _query()),
        (_failed(pattern="private"), _query()),
        (_failed(label="tier=private"), _query()),
        (_failed(field="metadata.name=private-deploy"), _query()),
        (_failed(), _query(params={"label_selector": ""})),
        (_failed(label="null"), _query(params={"label_selector": "null"})),
        (_failed(namespace="other"), _query()),
        (_failed(), _query(scope={"resource": "pods"})),
        (_failed(), _query(scope={"api_version": "apps/v2"})),
        (_failed(), _query(scope={"namespace": "other"})),
        (_failed(), _query(change={"total_items_processed": 3})),
        (_failed(), _query(_EXPR.replace("containers[]", "initContainers[]"))),
        (_failed(), _query(_EXPR.replace("containers[]", "containers | reverse | .[]"))),
        (_failed(), _query(rows=[dict(_BASE, containers=None)])),
    ],
)
def test_an_existing_check_cannot_authorize_another_scope_projection_or_result(source, query):
    assert not _trace(_raw([source], [query])["messages"])


@pytest.mark.parametrize("idx", [3, 5])
@pytest.mark.parametrize("damage", ["echo", "identity", "status", "extra"])
def test_recheck_each_request_and_its_own_visible_reply(idx, damage):
    messages = _raw([_failed()], [_query()])["messages"]
    reply = messages[idx]
    if damage == "echo":
        reply["content"] = reply["content"].replace("deployments", "other", 1)
    elif damage == "identity":
        reply["content"] = reply["content"].replace(reply["tool_call_id"], "other", 1)
    elif damage == "status":
        reply["status"] = "error"
    else:
        reply["data"] = "other"
    assert not _trace(messages)


@pytest.mark.parametrize("change", [{"column": 2}, {"turn": True}, {"issued": 2}, {"visible_from": 3}])
def test_an_explicit_exact_receipt_is_required(change):
    messages = _raw([_failed()], [_query()])["messages"]
    assert not _trace(messages, [])
    assert not _trace(messages, [{**_CHECK, **change}])
