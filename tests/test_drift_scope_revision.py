"""Only describe a single chosen draft. Do not infer an omitted field across the batch."""

from copy import deepcopy

import pytest
from test_drift_metadata_rows import (
    _DIRECT,
    _KEY,
    _MAP,
    _ROW,
    _TABLE,
    _origin,
    _page,
    _pick,
)
from test_drift_scope_changes import _changes, _later
from test_tool_localization_query import _raw

_ALIAS = ".items[]|{revision:.metadata.creationTimestamp,n:.metadata.name}"
_NO_KEY = _ALIAS.replace("{", "{id:.metadata.uid,")
_UNKNOWN = _DIRECT.replace("created:.metadata.creationTimestamp", "created:empty")


def _links(h):
    before = deepcopy(h)
    actor, selected = _later(h)
    drawn = _changes(actor, h[:4], selected)
    assert drawn and h == before and actor.active
    assert all(
        token not in repr(drawn) for token in (_KEY, "private", "7654321", "metadata.", "creationTimestamp")
    )
    return drawn["links"]


@pytest.mark.parametrize(
    "expr,target,phrase",
    [
        (_NO_KEY, "not_projected", "没有选取"),
        (_MAP, "map", "全部注解"),
        (_DIRECT.replace("{", "{id:.metadata.uid,"), "key", "是否有值要看回包"),
        (_UNKNOWN, None, "尚不能确认所需字段"),
    ],
)
def test_keep_existing_filter_and_switch_checks_while_describing_one_field(expr, target, phrase):
    h = _raw([_origin(pattern="private")], [_page([_ROW], expr)])["messages"]
    [link] = _links(h[:5])
    current = link["current"]
    assert current["state"] == "partial" and {"projection", "row_filter", "tool"} == set(current["confirm"])
    assert all(value in link["note"] for value in ("已换工具", "核对显示对象", phrase))
    assert current.get("revision_request") == ({"target": target, "selected": False} if target else None)
    h[5]["content"] = "bad"
    assert _links(h) == [link]


def test_concurrent_lookup_remains_separate_including_name_predicate_and_unknowns():
    chosen = _pick('.metadata.name=="private"')
    h = _raw([_origin()], [_page([_ROW], expr) for expr in [_NO_KEY, chosen, _UNKNOWN]])["messages"]
    negatives, direct, unknown = _links(h[:5])
    assert [row["current"]["issued"] for row in (negatives, direct, unknown)] == [2, 3, 4]
    assert "这条查询没有选取" in negatives["note"] and "按对象名筛选" not in negatives["note"]
    assert direct["current"]["revision_request"] == {"target": "key", "selected": True}
    assert "按对象名筛选" in direct["note"]
    assert "revision_request" not in unknown["current"]
    h[5:8] = reversed(h[5:8])
    assert _links(h) == [negatives, direct, unknown]


def test_unrelated_metadata_key_or_missing_origin_proposal_gives_no_revision_finding():
    origin = _origin(columns=_TABLE.replace(_KEY, "example.org/team"))
    h = _raw([origin], [_page([_ROW], _NO_KEY)])["messages"]
    assert _links(h) == []


def test_simple_proposal_is_not_an_unknown_projection():
    expr = _DIRECT.replace("n:", "c1:").replace("created:", "c2:").replace("r:", "c3:")
    h = _raw([_origin()], [_page([_ROW], expr)])["messages"]
    [link] = _links(h)
    assert link["current"]["state"] == "compared"
    assert "revision_request" not in link["current"]


def test_previously_comparable_alias_still_shows_the_missing_field_once():
    h = _raw([_origin()], [_page([_ROW], _ALIAS)])["messages"]
    [link] = _links(h)
    assert link["current"]["state"] == "compared" and "revision_request" not in link["current"]
    assert ["revision", "removed"] in link["current"]["changes"]
    assert link["note"].count("发布序号") == 1
