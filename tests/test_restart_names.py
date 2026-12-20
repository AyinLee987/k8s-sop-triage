"""The first declared image and the first status need not belong to the same container."""

import json
from copy import deepcopy

import pytest
import restart_handoff as old
import restart_named_replay as named
from test_restart_coverage import page
from test_tool_coach_query import _prefix

from triage import restart_coverage, restart_names


def _request(page):
    return next(m["tool_calls"][0] for m in _prefix([page]) if m.get("tool_calls"))


@pytest.mark.parametrize("options", [{}, {"field": "metadata.name=private"}, {"label": "app=test"}])
def test_private_preview_retains_scope_and_does_not_touch_the_draft(options):
    req = _request(page("private-1 0", **options))
    before = deepcopy(req)
    preview = restart_names.preview(req)
    original = json.loads(req["function"]["arguments"])
    assert preview == {
        **original,
        "columns": "NAME:.metadata.name,STATUS_NAMES:.status.containerStatuses[*].name,STATUS_RESTARTS:.status.containerStatuses[*].restartCount",
    }
    assert req == before


@pytest.mark.parametrize(
    "options",
    [
        {"pattern": "private"},
        {"pattern": "null"},
        {"namespace": "other"},
        {"kind": "jobs"},
        {"path": restart_coverage._ALL},
    ],
)
def test_avoid_attaching_new_columns_to_unsupported_or_text_filtered_tables(options):
    assert restart_names.preview(_request(page("private-1 0", **options))) is None


@pytest.mark.parametrize("replacement", ["STATUS_NAMES:", "STATUS_RESTARTS:", "NAME:", "has space:"])
def test_alias_collision_or_invalid_header(replacement):
    req = _request(page("private-1 0"))
    req["function"]["arguments"] = req["function"]["arguments"].replace("RESTARTS:", replacement)
    assert restart_names.preview(req) is None


def _count(req, msg, c="server"):
    before = deepcopy((req, msg))
    found = restart_names.count(req, msg, pod="cart-west", container=c)
    assert (req, msg) == before
    return found


def test_both_named_values_matter_even_when_counter_order_reverses():
    assert named.verify() == {"named": 3}
    cols, lines = named.named("late")
    lines[2] = lines[2].replace("log-shipper,server 0,3", "server,log-shipper 3,0")
    req, msg = old.receipts([(cols, lines)])
    assert _count(req["tool_calls"][0], msg) == 3
    assert _count(req["tool_calls"][0], msg, "unknown") is None


@pytest.mark.parametrize(
    "repl",
    [
        "server,server 0,3",
        "log-shipper 3,0",
        "log-shipper,server 3",
        "server,other 0,x",
        "<none>,server 0,3",
        "server,x 2147483648,0",
    ],
)
def test_missing_unbound_or_ambiguous_values_are_never_zero(repl):
    cols, lines = named.named("late")
    lines[2] = lines[2].replace("log-shipper,server 0,3", repl)
    req, msg = old.receipts([(cols, lines)])
    assert _count(req["tool_calls"][0], msg) is None


@pytest.mark.parametrize(
    "damage",
    [
        {"name": "other"},
        {"status": "error"},
        {"tool_call_id": "elsewhere"},
        {"images": ["private"]},
        {"content": "0"},
        {"role": "user"},
    ],
)
def test_reject_unbound_response(damage):
    req, msg = old.receipts([named.named("late")])
    assert _count(req["tool_calls"][0], msg | damage) is None
