"""An explicit change invalidates old observations, never the issue ledger."""

from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_decision import _NAME, _SIDES, _batch, _page, _pair, _partial

from scripts import service_pair_controls as fixture
from triage import service_decision as decision


def _alternate(side):
    params, data = _page(side)
    key = "field_selector" if side == "service" else "label_selector"
    params[key] = data["scope"][key] = None
    return _exchange(params, data, "alternate-" + side)[:2]


@pytest.mark.parametrize("boundary", (0, -1, 1.5, True, False, "2", 3, [], {}))
def test_validate_against_prefix_before_linking(boundary):
    history = _batch(_partial())
    extra = _batch(_pair("service"), _pair("slice"))
    assert decision.preview(history, _NAME, budget=2, since_turn=boundary) is None
    assert decision.link(history, _NAME, extra, budget=2, since_turn=boundary) is None


@pytest.mark.parametrize("timing", ("before", "after", "pending", "failed", "first"))
@pytest.mark.parametrize("old", _SIDES)
def test_delayed_old_reply_settles_without_freshening(old, timing):
    young = next(s for s in _SIDES if s != old)
    prior, late = _pair(old)
    query, reply = _pair(young)
    if timing == "failed":
        late["status"] = "error"
    extra = {
        "first": [late, query, reply],
        "before": [query, late, reply],
        "after": [query, reply, late],
        "pending": [query, reply],
        "failed": [query, reply, late],
    }[timing]
    result = decision.link([prior], _NAME, extra, budget=1, since_turn=2)
    assert result["need"] == old and result["target_ready"] is None
    assert result["already_issued"] == [old] and result["selected"] == [young]
    assert result["unverified"] == []
    assert result["pending"] == ([old] if timing == "pending" else [])
    assert result["window"] == {
        "since_turn": 2,
        "earlier_fixed": [old],
        "earlier_pending": result["pending"],
        "blocked_by_prior": [old],
    }
    assert result["evidence"] == {old: [], young: [{"issued": 2, "turn": 2, "visible_from": 3}]}


@pytest.mark.parametrize("budget", (0, 1, 2))
@pytest.mark.parametrize("name,mode,need,count", tuple(fixture._matrix()))
def test_never_erase_current_conflicts_or_renumber_issues(name, mode, need, count, budget):
    old = _batch(*(_pair(s, service=name, cid="earlier-" + s) for s in _SIDES))
    latest = _batch(*(_pair(s, mode, service=name) for s in _SIDES))
    messages = old + latest
    before = deepcopy(messages)
    first = decision.preview(messages, name, budget=budget, since_turn=1)
    assert first.summary.pop("window") == {
        "since_turn": 1,
        "earlier_fixed": [],
        "earlier_pending": [],
        "blocked_by_prior": [],
    }
    assert first == decision.preview(messages, name, budget=budget)
    result = decision.preview(messages, name, budget=budget, since_turn=2).summary
    assert (result["need"], result["target_ready"]) == (need, count)
    assert result["window"]["blocked_by_prior"] == []
    assert result["window"]["earlier_fixed"] == list(_SIDES)
    assert result["slice_basis"] == 4
    assert result["evidence"] == {
        s: [{"issued": i, "turn": 2, "visible_from": 3}] for i, s in enumerate(_SIDES, 3)
    }
    assert messages == before


def test_boundary_excludes_only_pre_change_conflicts():
    prior = _batch(_partial(target=9999), _pair("slice", "public_port", cid="old"))
    current = _batch(_pair("service"), _pair("slice"))
    messages = prior + current
    assert decision.preview(messages, _NAME, budget=1).summary["need"] == "conflict"
    assert decision.preview(messages, _NAME, budget=1, since_turn=2).summary["need"] == "matched"
    observed = messages + _batch(_pair("slice", "public_port", cid="later"))
    assert decision.preview(observed, _NAME, budget=1, since_turn=2).summary["need"] == "conflict"


@pytest.mark.parametrize("budget", (0, 1, 2))
def test_new_issue_window_with_alternate_complete_pages(budget):
    history = _batch(*(_alternate(s) for s in _SIDES))
    assert decision.preview(history, _NAME, budget=budget).summary["need"] == "matched"
    plan = decision.preview(history, _NAME, budget=budget, since_turn=2)
    expected = list(_SIDES)[:budget]
    assert plan.summary["selected"] == expected
    assert plan.summary["deferred"] == list(_SIDES)[budget:]
    extra = _batch(*(_pair(s) for s in expected))
    result = decision.link(history, _NAME, extra, budget=budget, since_turn=2)
    assert result["need"] == ("both", "slice", "matched")[budget]
    assert result["window"]["blocked_by_prior"] == result["pending"] == []
    assert (
        decision.link(history, _NAME, extra + [_pair("service", cid="orphan")[1]], budget=budget, since_turn=2)
        is None
    )
    assert (
        decision.link(history, _NAME, extra + list(_pair("slice", cid="one-more")), budget=budget, since_turn=2)
        is None
    )
    for secret in ("private", "jq_expr", "192.0.2.", "boutique", _NAME, "alternate-"):
        assert secret not in repr(plan) + repr(result)


def test_boundary_counts_assistant_messages_even_without_tool_calls():
    old = _batch(_pair("service"), _pair("slice"))
    history = [{"role": "user", "content": "start"}, *old, {"role": "assistant", "content": "prior"}]
    for turn in (2, 3):
        plan = decision.preview(history, _NAME, budget=2, since_turn=turn)
        assert plan.queries == ()
        assert plan.summary["window"]["blocked_by_prior"] == list(_SIDES)
        assert plan.summary["need"] == "both"
        assert decision.link(history, _NAME, _pair("service", cid="again"), budget=2, since_turn=turn) is None
    assert decision.preview(history, _NAME, budget=2, since_turn=4) is None
    assert decision.link(history, _NAME, _pair("slice")[1:], budget=2, since_turn=3) is None
    assert decision.preview([], _NAME, budget=2, since_turn=1).summary["need"] == "both"


def test_current_failure_does_not_blame_earlier_copy_of_same_query():
    old = _batch(_pair("service"), _pair("slice"))
    now = _batch(_pair("service", cid="new"))
    now[-1]["status"] = "error"
    result = decision.preview(old + now, _NAME, budget=2, since_turn=2).summary
    assert result["unverified"] == ["service"]
    assert result["window"]["blocked_by_prior"] == ["slice"]
    assert result["need"] == "both"
