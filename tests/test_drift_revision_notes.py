"""Optional post-reply cautions tied to an individual historic request, never to the whole job."""

import json
from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_decision_ports import _selector
from test_drift_endpoint_followup import _drive
from test_drift_metadata_rows import _KEY, _ROW, _origin, _page
from test_drift_verified_prompt import _tails
from test_table_columns import _NAME, _table

from triage import drift_metadata_followup, drift_prompt


def _other(**kwargs):
    return _page([{"n": "private-a"}], ".items[] | {n:.metadata.name}", **kwargs)


def _copy(o, h, budget=1024, flag=True, compacted=False):
    before = deepcopy((h, o.current, o.first_verified))
    result = o.next_verified_input(h, compacted=compacted, max_added_bytes=budget, metadata_followup=flag)
    assert before == (h, o.current, o.first_verified)
    return result


def _last(*batches, reverse=False):
    drive = _drive(*batches, reverse=reverse)
    for _ in batches[:-1]:
        next(drive)
    return next(drive)


def test_visible_for_one_choice_without_writing_back_or_exposing_data():
    drive = _drive([_origin()], [_other()], [_other()])
    o, h, old = next(drive)
    assert _copy(o, h) == old
    o, h, old = next(drive)
    assert old is None and _copy(o, h, flag=False) is None and _copy(o, h, flag=1) is None
    assert _copy(o, h[:-1]) is None and _copy(o, h, compacted=True) is None
    o.first_verified.clear()
    o.current.clear()
    out = _copy(o, h)
    [text] = _tails(h, out)
    assert text.startswith("\n\n" + drift_prompt._REVISION)
    assert all(k in text for k in ("#1", "#2", _KEY, "若仍需"))
    assert not any(k in text for k in ("private", "boutique", "jq_expr", "未修复", "重试"))
    assert not drift_prompt._clean(out) and _copy(o, out) is None
    assert _copy(o, h, len(text.encode())) == out and _copy(o, h, len(text.encode()) - 1) is None
    out[-1]["content"] += "mutated"
    assert _copy(o, h) != out
    o, h, old = next(drive)
    assert _copy(o, h) == old is None


def test_filter_scope_changes_and_alias_dont_prove_revision():
    expr = '.items[] | select(.metadata.name=="private-a") | {revision:.metadata.creationTimestamp}'
    page = _page([{"revision": "2026-03-07"}], expr)
    o, h, _ = _last([_origin(label="app=private", pattern="private")], [page])
    [text] = _tails(h, _copy(o, h))
    assert all(k in text for k in ("选择器参数不同", "另按名称", "整行筛选", _KEY))
    assert "private" not in text and "2026" not in text


@pytest.mark.parametrize("reverse", [False, True])
def test_budget_preserves_the_previous_verified_location_and_order(reverse, monkeypatch):
    o, h, old = _last([_origin()], [_time(), _other()], reverse=reverse)
    new = _copy(o, h)
    [where] = _tails(h, old)
    extra = [s for s in _tails(h, new) if s != where]
    assert len(extra) == 1 and "#3" in extra[0] and drift_prompt._REVISION in extra[0]
    index = next(i for i in (-2, -1) if h[i]["name"] == "kubernetes_jq_query")
    assert h[index]["tool_call_id"] == h[-3]["tool_calls"][1]["id"]
    assert new[index]["content"] == h[index]["content"] + extra[0]
    budget = len((where + extra[0]).encode())
    assert _copy(o, h, budget) == new and _copy(o, h, budget - 1) == old
    monkeypatch.setattr(drift_metadata_followup, "revision_notes", lambda *_: 1 / 0)
    assert _copy(o, h) == old


@pytest.mark.parametrize("where", ["first", "between", "last"])
@pytest.mark.parametrize(
    "peer",
    [
        _page([_ROW]),
        _table("replicasets", _NAME),
        _table("rs", _NAME),
        _table("ReplicaSet", _NAME),
        _table("replicasets.apps", _NAME),
        _table("unknown", _NAME),
    ],
)
def test_possible_peer_coverage_or_alias_suppresses_optional_advice(where, peer):
    batches = [[_origin()], [_other()]]
    if where == "between":
        batches.insert(1, [peer])
    else:
        batches[int(where == "last")].append(peer)
    o, h, old = _last(*batches)
    assert _copy(o, h) == old


def test_unrelated_table_can_coexist_but_multiple_origins_cannot_be_attributed():
    o, h, _ = _last([_origin()], [_table("services", _NAME), _other()])
    assert _copy(o, h)
    o, h, old = _last([_origin(), _origin()], [_other()])
    assert _copy(o, h) == old


@pytest.mark.parametrize(
    "page",
    [
        _page([_ROW]),
        _other(version="v1"),
        _other(total=2),
        _page([], ".items[]|{n:.metadata.name}"),
        _page([{"n": "private-a", "extra": "x"}], ".items[]|{n:.metadata.name}"),
        _page([{"n": "private-a", "ns": "other"}], ".items[]|{n:.metadata.name,ns:.metadata.namespace}"),
        _page([{"n": "private-a", "m": "private-b"}], ".items[]|{n:.metadata.name,m:.metadata.name}"),
        _page([{"n": "private-a"}, {"n": "private-a"}], ".items[]|{n:.metadata.name}"),
        _page([{"n": "private-a"}], '.items[]|select(.metadata.name=="private-b")|{n:.metadata.name}'),
        _page([{"m": {}}], ".items[]|{m:.metadata}"),
        _selector(_other(), "field_selector", "metadata.name=private-b", "metadata.name=private-b"),
    ],
)
def test_no_claim_from_a_different_field_or_bad_reply(page):
    o, h, old = _last([_origin()], [page])
    assert _copy(o, h) == old


def test_receipt_change_cannot_override_sealed_copy():
    o, h, _ = _last([_origin()], [_other()])
    assert _copy(o, h)
    replaced = deepcopy(h)
    replaced[-1]["content"] = replaced[-1]["content"].replace("private-a", "private-b")
    assert replaced != h and not _copy(o, replaced)


def test_tampered_echo_or_response_shape_cannot_supply_a_note():
    page = _other()
    data = json.loads(page["result"]["data"])
    data["scope"]["namespace"] = "other"
    page["result"]["data"] = json.dumps(data)
    o, h, old = _last([_origin()], [page])
    assert _copy(o, h) == old


@pytest.mark.parametrize(
    "pattern,excluded,count",
    [
        ("^private-a$", "metadata.name!=private-a", 1),
        ("^private-a$", None, 2),
        ("^private-a$|^private-a$", None, 2),
        ("^private-a$|^private-b$", "metadata.name!=private-a", 2),
    ],
)
def test_fully_anchored_anonymous_filter_cannot_supply_impossible_rows(pattern, excluded, count):
    expr = ".items[]|select(.metadata.name|test(" + json.dumps(pattern) + "))|"
    direct = expr + '{rev:.metadata.annotations["' + _KEY + '"]}'
    miss = expr + "{n:.spec.replicas}"
    args = {"field": excluded} if excluded else {}

    def scoped(page):
        if excluded:
            return _selector(page, "field_selector", excluded, excluded)
        return page

    o, h, old = _last([_origin(**args)], [scoped(_page([{"n": 3}] * count, miss))])
    assert _copy(o, h) == old
    o, h, _ = _last([_origin(**args)], [scoped(_page([{"rev": "2"}] * count, direct))])
    [p] = o.first_metadata_followup(h, compacted=False)["pages"]
    assert not p["first_value"] and "values" not in p


@pytest.mark.parametrize(
    "extra",
    [".metadata", ".metadata.annotations", r".metadata.annotations.deployment\.kubernetes\.io/revision"],
)
def test_original_table_may_itself_already_have_the_key(extra):
    from test_drift_metadata_rows import _TABLE

    o, h, old = _last([_origin(columns=_TABLE + ",OTHER:" + extra)], [_other()])
    assert _copy(o, h) == old


def test_unanchored_pattern_or_distinct_names_can_keep_multiple_values():
    for pattern in ("^private-", "^private-a$|^private-b$"):
        expr = ".items[]|select(.metadata.name|test(" + json.dumps(pattern) + "))|{r:.spec.replicas}"
        o, h, _ = _last([_origin()], [_page([{"r": 3}, {"r": 2}], expr)])
        assert _copy(o, h)


def test_source_field_selector_can_contradict_its_own_returned_table():
    field = "metadata.name=private-a"
    o, h, old = _last(
        [_origin(names=("private-b",), field=field)], [_selector(_other(), "field_selector", field, field)]
    )
    assert _copy(o, h) == old
