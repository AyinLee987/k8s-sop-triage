"""The selected wire request, its receipt and a later read can each omit selectors."""

from __future__ import annotations

import json
from copy import deepcopy

import pytest
from test_caller_comparison import _history, _pages
from test_decision_correction import _walk
from test_endpoint_dispatch import SECOND, _bad
from test_field_recheck import _good, _repeat
from test_port_recheck import _END, _again, _check
from test_selector_dispatch_audit import _OMIT, _call
from test_tool_localization_query import _raw

from triage import field_evidence, field_recheck


def _page(omit, *, repeat=False):
    row = _repeat() if repeat else _good()
    payload = row["result"]
    if not repeat:
        payload["data"] = json.dumps({**json.loads(payload["data"]), "total_items_processed": 1})
    for key in omit:
        del payload["params"][key]
    return row


def _sequence(first, later):
    before = _raw([_bad()], [_call(SECOND, first)], [later])["messages"]
    actual = _raw([_bad()], [_page(first)], [later])["messages"]
    return [*before[:-4], *actual[-4:]], actual


_FULL = {"state": "complete", "scope": "slices", "rows": 1, "populated": 1}


@pytest.mark.parametrize("first", _OMIT)
@pytest.mark.parametrize("again", _OMIT)
@pytest.mark.parametrize("repeat", [False, True])
def test_visible_receipts_are_per_attempt(first, again, repeat):
    sequence, actual = _sequence(first, _page(again, repeat=repeat))
    saved = deepcopy(sequence)
    assert field_evidence.addresses(actual[4]["tool_calls"][0], actual[5]) == _FULL
    pending, steps = _walk(sequence[:-2], "fields")
    assert steps == [False, True, False]
    assert pending.latest["recheck"]["pending"] == [3] and not pending.latest["recheck"]["last"]
    actor, steps = _walk(sequence, "fields")
    assert steps == [False, True, False, False]
    assert actor.adopted["receipt"] == "nonempty" and actor.evidence == _FULL
    verdict = {"state": "repeat_text"} if repeat else {"state": "nonempty", "evidence": _FULL}
    assert actor.latest["recheck"]["last"] == [{"issued": 3, "turn": 3, **verdict}]
    assert not actor.latest["recheck"]["pending"] and actor.latest["recheck"]["source"] == 2
    assert all(value not in repr(vars(actor)) for value in ("peers", "192.0.2.", "jq_expr", "tool_call_id"))
    assert saved == sequence


@pytest.mark.parametrize("which", [1, 2])
@pytest.mark.parametrize(
    "change", ["version", "missing", "empty", "selector", "namespace", "resource", "echo", "status"]
)
def test_each_scope_needs_its_own_echo_and_nulls(which, change):
    keys = _OMIT[-1]
    sequence, actual = _sequence(keys, _page(keys))
    reply = sequence[2 * which + 3]
    header, body = reply["content"].split('{"scope":', 1)
    data = json.loads('{"scope":' + body)
    if change == "echo":
        header = header.replace('"kind":', '"field_selector": null, "kind":', 1)
    elif change == "missing":
        del data["scope"]["field_selector"]
    elif change == "status":
        reply["status"] = "error"
    else:
        key = {"version": "api_version", "selector": "field_selector", "empty": "field_selector"}.get(
            change, change
        )
        data["scope"][key] = "" if change == "empty" else "private"
    reply["content"] = header + json.dumps(data)
    actor, _ = _walk(sequence, "fields")
    if which == 1:
        assert actor.adopted["receipt"] == "unverified" and actor.evidence is None
        assert actor.latest["recheck"]["last"][0]["evidence"] == _FULL
    else:
        assert actor.adopted["receipt"] == "nonempty" and actor.evidence == _FULL
        assert actor.latest["recheck"]["last"] == [{"issued": 3, "turn": 3, "state": "unverified"}]
    req = actual[2 * which + 2]["tool_calls"][0]
    assert field_evidence.addresses(req, reply) == {"state": "unverified"}


@pytest.mark.parametrize(
    "key,value",
    [
        ("namespace", None),
        ("namespace", "other"),
        ("field_selector", ""),
        ("label_selector", "x=y"),
        ("kind", "pods"),
        ("kind", "services"),
        ("extra", None),
        ("jq_expr", "invalid"),
    ],
)
@pytest.mark.parametrize("side", [0, 1])
def test_do_not_generalize_which_filters_can_vary(key, value, side):
    items = [_page(_OMIT[-1]), _page(())]
    items[side]["result"]["params"][key] = value
    history = _raw(*([item] for item in items))["messages"]
    assert field_recheck.review(history[:-2], source=1) is None
    assert field_recheck.review(history, source=1) is None


@pytest.mark.parametrize("first", _OMIT)
@pytest.mark.parametrize("compact", [True, False])
def test_changed_ports_need_two_new_pages_even_after_a_compact_slice(first, compact):
    slices, service, _ = _pages()
    for key in first:
        del slices[0][key]
    initial = _history(slices, service)
    changed = _again(compact=compact, change="slice", reverse=True)
    note = _check([*initial, *changed, _END])
    assert note["last"]["comparison"]["state"] == "different"
    assert note["last"]["changes_from_first"]["agreement_changed"] is True
    assert _check([*initial, *changed, *_again("slice", tag="third"), _END])["last"]["state"] == "one_side"
