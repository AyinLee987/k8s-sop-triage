"""Show a same-target comparison only at the verified first follow-up choice."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_drift_metadata_rows import _ROW, _origin, _page
from test_drift_proposal_matches import _fixed, _log
from test_log_arguments import FIXED, broken
from test_table_columns import _service
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from triage.decision_drift_observer import DriftObserver


def _changes(actor, history, model, compacted=False):
    return actor.first_request_changes(history, model, compacted=compacted)


def _selected(actor, h, i):
    model = _model(h[i])
    _inspect(actor, model)
    assert _changes(actor, h[:i], model) is None
    _choose(actor, h[:i], model, tools=_tools())
    assert actor.active
    return model


def _fresh(h):
    actor = DriftObserver(h[:2], **_ARGS)
    first = _selected(actor, h, 2)
    assert _changes(actor, h[:2], first) == {"turn": 1, "links": []}
    return actor


def _later(h):
    actor = _fresh(h)
    model = _selected(actor, h, 4)
    return actor, model


def test_same_first_as_of_now_neither_old_receipts_nor_next_request_can_change_the_comparison():
    h = _log([_fixed()], [_fixed()])
    actor, m = _later(h)
    before = deepcopy(h), m.model_dump()
    actual = _changes(actor, h[:4], m)
    (one,) = actual["links"]
    assert one["source"] == {"kind": "invalid_arguments", "target": "log", "turn": 1, "issued": 1}
    assert one["current"]["candidate"] == "exact" and "仍需看回包" in one["note"]
    assert all(k not in repr(actual) for k in ("private", SECRET, "2025-", FIXED["pod_name"]))
    actor.current.clear()
    actor.first_verified[0].clear()
    one["source"].clear()
    assert _changes(actor, h[:4], m)["links"][0]["source"]["issued"] == 1
    assert (h, m.model_dump()) == before
    assert actor.first_verified_after_replies(h[:6], compacted=False)
    assert _changes(actor, h[:4], m) is None
    last = _selected(actor, h, 6)
    assert _changes(actor, h[:6], last) == {"turn": 3, "links": []}


def test_skip_distinct_pod_then_show_both_parallel_drafts_in_issue_order():
    h = _log(
        [result(params=FIXED | {"pod_name": "elsewhere"})],
        [_fixed(), result(params=FIXED | {"filter": "other"})],
    )
    actor, m = _later(h)
    assert not _changes(actor, h[:4], m)["links"]
    latest = _selected(actor, h, 6)
    a, b = _changes(actor, h[:6], latest)["links"]
    assert a["current"]["issued"] == 3 and b["current"]["issued"] == 4
    assert "改了包含条件" in b["note"] and "#4" in b["note"]


def test_service_port_and_selector_removed_in_a_successful_looking_draft():
    h = _raw([_service()], [_reduced()])["messages"]
    actor, m = _later(h)
    (link,) = _changes(actor, h[:4], m)["links"]
    assert link["current"]["cleared"]
    assert all(part in link["note"] for part in ("少了应用选择器、服务端口", "核对要查的端口范围"))


def test_new_query_only_removes_the_table_filter_and_projection_may_still_be_unknown():
    h = _raw([_origin(pattern="private")], [_page([_ROW])])["messages"]
    actor, m = _later(h)
    (link,) = _changes(actor, h[:4], m)["links"]
    assert "已换工具" in link["note"] and "核对显示对象" in link["note"]
    assert link["current"]["candidate"] == "no_same_tool"


@pytest.mark.parametrize(
    "mode", ["compacted", "future", "receipt", "id", "body", "cache", "missing", "pending", "inactive"]
)
def test_changed_boundaries_stay_silent(mode):
    h = _log([_fixed()], [_fixed()])
    actor, m = _later(h)
    prefix = deepcopy(h[:4])
    if mode == "future":
        prefix = h[:6]
    elif mode == "receipt":
        prefix[3]["content"] += "changed"
    elif mode == "id":
        m.tool_calls[0].id = "other"
    elif mode == "body":
        m.tool_calls[0].function.arguments += " "
    elif mode == "cache":
        prefix[1]["token_count"] = 55
    elif mode == "missing":
        m = None
    elif mode == "pending":
        _inspect(actor, _model(h[6]))
    elif mode == "inactive":
        actor.active = False
    assert _changes(actor, prefix, m, compacted=mode == "compacted") is None


def test_only_first_target_from_strictly_readable_parameters_is_comparable():
    h = _log([_fixed()], [_fixed()])
    h[4]["tool_calls"][0]["function"]["arguments"] = broken()
    actor, m = _later(h)
    assert _changes(actor, h[:4], m)["links"] == []
    third = _selected(actor, h, 6)
    (link,) = _changes(actor, h[:6], third)["links"]
    assert link["source"]["issued"] == 1 and link["current"]["issued"] == 3
    assert "拟查同一命名空间内的同名 Pod" in link["note"] and "仍需看回包" in link["note"]
