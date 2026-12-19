"""First-error follow-up projection from one visible page, without executing a query."""

from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_drift_container_fields_adversarial import (
    _EXPR,
    _IMAGE,
    _ROW,
    _messages,
    _page,
)
from test_drift_prefix_containers import _trace
from test_table_container_evidence import _query
from test_table_container_retry import _failed
from test_tool_localization_query import _raw

from scripts import decision_drift as cli
from scripts import drift_prefix_containers
from triage import container_projection

_SPARSE = dict(_ROW, name="private-sparse", pic=None)
_UNKNOWN = dict(_ROW, name="private-unknown", other=None, pic=None)


def test_direct_summary_is_not_an_ordered_array_and_only_counts_visible_pairs():
    messages = _messages(_page(rows=[_ROW, _SPARSE, _UNKNOWN]), _page(rows=[]))
    page, empty = _trace(messages)
    assert page == {
        "prior_turn": 1,
        "prior_issued": 1,
        "prior_visible_from": 2,
        "issued": 2,
        "turn": 2,
        "visible_from": 3,
        "projection": "second_fields",
        "objects": 3,
        "second_visible": 1,
        "second_missing_image": 1,
        "second_unknown": 1,
    }
    note = drift_prefix_containers.describe(page)
    assert "仅名称可见 1 个" in note and "是否有第二个容器未知 1 个" in note
    assert "不能指认" in note and "列表不足" not in note
    assert "空列表" in drift_prefix_containers.describe(empty)
    assert empty["objects"] == 0
    with pytest.raises(ValueError):
        container_projection.named_fields(_EXPR)
    # An incomplete source was never eligible for an ordered page.
    assert not _trace(_messages(_query()))


def test_an_unseen_reply_cannot_move_the_earliest_error_or_supply_a_followup(monkeypatch):
    h = _raw([_failed()], [_page(), _page(params={"namespace": "other"})])["messages"]
    original = deepcopy(h)
    monkeypatch.setattr(cli.dispatch_review, "_inputs", lambda _: [("case", h)])
    args = SimpleNamespace(stdin=False, learn=False, verify=True, followup=True, through_turn=2)

    def get():
        result = cli.collect(args)
        brief = cli._compact_verified(result, followup=True)
        return brief["records"][0], cli._render_verified(brief, result)

    early, _ = get()
    assert "container_pages" not in early["followups"][0]
    args.through_turn = None
    late, text = get()
    assert early["first_verified"] == late["first_verified"]
    assert late["followups"][0]["container_pages"] == _trace(h)
    assert "第 3 轮看到 #2" in text and "private" not in text and "不能指认" in text
    assert h == original


def test_same_scope_and_a_name_selector_are_checked_by_path_not_alias():
    expr = (
        ".items[]|{ workload:.metadata.name, ns:.metadata.namespace, "
        + _IMAGE
        + ",side:.spec.template.spec.containers[1].name}"
    )
    row = {"workload": _ROW["name"], "ns": "boutique", "side": _ROW["other"], "pic": _ROW["pic"]}
    field, label = "metadata.name=private-deploy", "team=private"

    def selected(item):
        q = _page(expr, [item], params={"field_selector": field, "label_selector": label})
        return _trace(_messages(q, field=field, label=label))

    assert selected(row)[0]["second_visible"] == 1
    assert not selected(dict(row, workload="other"))
    assert not selected(dict(row, ns="other"))


@pytest.mark.parametrize(
    "bad",
    [
        _EXPR.replace(".items[]", ".items[]?"),
        _EXPR.replace("|", "| select(.ok) |"),
        _EXPR + " | .",
        _EXPR.replace(".image", ".image // null"),
        _EXPR.replace("pic:", "other:"),
        _EXPR.replace("pic:", "namespace:"),
        _EXPR.replace("containers[1]", "containers[-1]"),
        _EXPR.replace("name:", "name:.metadata.name,name:"),
        _EXPR.replace("pic:", "pic:.metadata.name,x:"),
        _EXPR.replace("image", "im age"),
        _EXPR + " " * 4096,
    ],
)
def test_unsupported_expressions_cannot_be_matched_by_reusing_the_same_results(bad):
    assert not _trace(_messages(_page(bad)))


@pytest.mark.parametrize(
    "key,value",
    [
        ("name", "a..b"),
        ("name", "A"),
        ("other", "a.b"),
        ("other", "-a"),
        ("other", True),
        ("pic", ""),
        ("pic", "a b"),
        ("pic", ["private"]),
    ],
)
def test_values_are_typed_and_names_must_be_plausible(key, value):
    assert not _trace(_messages(_page(rows=[dict(_ROW, **{key: value})])))


@pytest.mark.parametrize(
    "path,value",
    [
        (".status.readyReplicas", True),
        (".spec.replicas", -1),
        (".spec.replicas", 2**31),
        ("(.status.readyReplicas // 0)", None),
        (".spec.template.spec.containers[0].image", None),
    ],
)
def test_auxiliary_fields_cannot_hide_a_contradiction(path, value):
    expr = _EXPR[:-1] + ",more:" + path + "}"
    assert not _trace(_messages(_page(expr, [dict(_ROW, more=value)])))
