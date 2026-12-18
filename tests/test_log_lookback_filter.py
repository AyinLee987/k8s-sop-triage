"""An explicit moving-window preview cannot become a generic or stream correction."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, broken
from test_log_filter_dispatch import _batch, _request
from test_table_dispatch import _prefix
from test_tool_preflight import _model
from test_trajectory_cost import result

from triage import (
    dispatch_budget,
    dispatch_draft,
    dispatch_response,
    dispatch_review,
    log_arguments,
)

_PARAMS = {
    **FIXED,
    "start_time": "-300",
    "end_time": None,
    "limit": 60,
    "filter": "private_timeout|warn",
    "exclude_filter": "healthz",
}
preview = dispatch_draft.preview_lookback_filter


def _messages(*texts):
    return [_batch(*(_request(n, s) for n, s in enumerate(texts, 1)))]


@pytest.mark.parametrize("field", ["filter", "exclude_filter"])
@pytest.mark.parametrize("seconds", [1, 90, 900])
@pytest.mark.parametrize("position", [1, 2])
def test_repair_only_two_quote_bytes_and_recheck_the_full_batch(
    field, seconds, position
):
    params = {**_PARAMS, "start_time": f"-{seconds}"}
    expected = json.dumps(params, indent=2).replace("\n", "\r\n")
    text = expected.replace(json.dumps(params[field]), params[field])
    items = [json.dumps({**params, "limit": 75})]
    items.insert(position - 1, text)
    messages = _messages(*items)
    before = deepcopy(messages)
    assert not log_arguments.diagnose(text)
    draft = preview(messages, position=position)
    assert draft.summary() == {"state": "ready", "positions": [position]}
    assert "private" not in repr(draft)
    wanted = deepcopy(before[-1])
    wanted["tool_calls"][position - 1]["function"]["arguments"] = expected
    assert draft.message == wanted
    assert preview([draft.message], position=position).state == "unchanged"
    draft.message["tool_calls"][0]["function"].clear()
    assert messages == before


@pytest.mark.parametrize("siblings", [0, 1, 3])
def test_no_silent_adoption_including_when_endpoint_preview_is_enabled(siblings):
    messages = _messages(
        broken(_PARAMS),
        *(json.dumps({**_PARAMS, "limit": n + 1}) for n in range(siblings)),
    )
    assert preview(messages, position=1).state == "ready"
    assert dispatch_budget.observe(messages).state == "none"
    for static in (False, True):
        review = dispatch_review.plan(messages, static_checks=static)
        assert [n.summary["action"] for n in review.items] == (
            ["verify"] if static else []
        )
        assert (
            dispatch_draft.prepare(messages, static_checks=static).state == "unchanged"
        )
    model = _model(messages[-1])
    for projections in (False, True):
        assert (
            dispatch_response.prepare([], model, projections_only=projections).state
            == "unchanged"
        )
    assert (
        dispatch_response.prepare_known_slice(
            [], model, api_version="discovery.k8s.io/v1"
        ).state
        == "unchanged"
    )


@pytest.mark.parametrize("value", [True, 0, -1, 2, None, "1", 1.0])
def test_select_a_specific_item_only(value):
    assert preview(_messages(broken(_PARAMS)), position=value).state == "invalid"


@pytest.mark.parametrize(
    "change",
    [
        {"end_time": "null"},
        {"end_time": ""},
        {"end_time": "-60"},
        {"start_time": "-901"},
        {"start_time": "-0"},
        {"start_time": "-01"},
        {"start_time": "-1e2"},
        {"start_time": None},
        {"start_time": "2026-01-01T00:00:00Z"},
        {"start_time": -15},
        {"limit": True},
        {"limit": 101},
        {"limit": 0},
        {"namespace": "private"},
        {"pod_name": "unknown-service"},
        {"container": "other"},
        {"filter": "warn|null"},
        {"filter": "warn| "},
        {"filter": "warn.*"},
        {"filter": "hello/there"},
        {"filter": "x" * 65},
        {"filter": "|".join(["warn"] * 17)},
        {"filter": "_hidden|undefined"},
        {"exclude_filter": "TIMEOUT|WARN"},
        {"exclude_filter": "warn.*"},
    ],
)
def test_do_not_relax_another_constraint_or_offer_a_known_empty_query(change):
    messages = _messages(broken({**_PARAMS, **change}))
    assert preview(messages, position=1) == dispatch_draft.Draft("held")


@pytest.mark.parametrize(
    "other", ["prior", "sibling", "omitted", "damaged", "other_field"]
)
def test_no_preview_when_two_requests_restore_the_same_arguments(other):
    current = broken(_PARAMS)
    if other == "prior":
        messages = _prefix([result(params=_PARAMS)], [result(params=_PARAMS)])
        messages[-1]["tool_calls"][0]["function"]["arguments"] = current
    elif other == "omitted":
        params = {**_PARAMS, "exclude_filter": None}
        messages = _messages(
            broken(params),
            json.dumps({k: v for k, v in params.items() if k != "exclude_filter"}),
        )
    else:
        peer = {
            "sibling": json.dumps(_PARAMS),
            "damaged": current,
            "other_field": broken(_PARAMS, "exclude_filter"),
        }[other]
        messages = _messages(current, peer)
    before = deepcopy(messages)
    assert preview(messages, position=1) == dispatch_draft.Draft("held")
    assert messages == before


def test_reject_missing_values_duplicate_keys_and_malformed_batches():
    for text in (
        broken(_PARAMS, replacement=""),
        broken(_PARAMS).replace("{", '{"limit":2,', 1),
        broken(_PARAMS).replace('"healthz"', "healthz"),
    ):
        assert preview(_messages(text), position=1).state == "held"
    assert preview(_messages(broken()), position=1).state == "unchanged"
    assert preview(_messages(json.dumps(_PARAMS)), position=1).state == "unchanged"
    assert preview([], position=1).state == "invalid"
