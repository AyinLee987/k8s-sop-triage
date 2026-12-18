"""Expose the recommendation check exactly once at an unchanged normal stop."""

import json
from copy import deepcopy
from itertools import permutations

import pytest
from test_catalog_answer import draft, route
from test_catalog_coach import FRONT, POD, A, B, C, live
from test_decision_observer import _inspect, _tools
from test_decision_preview_observer import _ARGS, _model, _walk
from test_decision_previews import _check, _run

from triage import catalog_answer, decision_preview_observer, decision_previews


@pytest.mark.parametrize("pending", [draft(), route()])
@pytest.mark.parametrize("scope", decision_previews.SCOPES)
@pytest.mark.parametrize("evidence", [True, False])
def test_preview_keeps_evidence_out_of_the_draft_slots(pending, scope, evidence):
    history = live()
    rows = [*history, pending]
    before = deepcopy(rows)
    entry = _check(rows, scope=scope, evidence=evidence)
    expected = catalog_answer.review(history, pending) if evidence else None
    assert entry.get("catalog_check") == expected
    assert entry["tool"] is entry["answer"] is None
    actor, alerts = _walk(rows, scope, evidence=evidence)
    assert not alerts and actor.catalog_check == expected and not actor.active
    actor.inspect_choices(None)
    assert actor.catalog_check is None
    assert rows == before


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_mixed_receipts_have_separate_display_coordinates(order):
    h = live()
    batch = {"role": "assistant", "tool_calls": [m["tool_calls"][0] for m in h[::2]]}
    history = [batch, *(h[2 * i + 1] for i in order), route()]
    assert "catalog_check" not in _check([batch], evidence=True)
    result = _check(history, evidence=True)["catalog_check"]
    assert result["visible_from"] == result["turn"] == 2
    for i, key in enumerate(("image", "lists", "frontend")):
        assert (result[key]["issued"], result[key]["returned"]) == (i + 1, order.index(i) + 1)
        assert f"调用 {i + 1}，回包 {order.index(i) + 1}" in catalog_answer.describe(result)


@pytest.mark.parametrize("bad", ["truncated", "signed", "compacted", "changed", "duplicate", "unseen"])
def test_invalid_provider_response_never_exposes_a_recommendation_question(bad):
    history = live()
    actor = decision_preview_observer.PreviewObserver([], **_ARGS, evidence=True)
    for i in range(0, len(history), 2):
        request = _model(history[i])
        _inspect(actor, request)
        assert actor.choose(history[:i], request, compacted=False, tools=_tools()) is request
        assert actor.latest and actor.catalog_check is None
    m = _model(route())
    if bad == "signed":
        m.thought_signature = "private"
    if bad != "unseen":
        _inspect(actor, m, reason="length" if bad == "truncated" else "stop")
    if bad == "duplicate":
        _inspect(actor, m)
    if bad == "changed":
        m.content += " "
    assert actor.choose(history, m, compacted=bad == "compacted", tools=None) is m
    assert actor.catalog_check is actor.alert is None and not actor.active


@pytest.mark.parametrize("pending", [draft(), route()])
def test_cli_discloses_only_safe_coordinates_in_the_opt_in_report(pending):
    data = json.dumps([*live(), pending]).encode()
    old = json.loads(_run(data, "--json").stdout)
    current = json.loads(_run(data, "--json", "--evidence").stdout)
    (note,) = current.pop("catalog_checks")
    assert note.pop("run") is None and note == catalog_answer.review(live(), pending)
    assert current == old and current["selected"] == 0
    text = _run(data, "--evidence").stdout.decode()
    assert "调用 2，回包 2" in text and "若镜像表" in text
    assert "推荐列表" not in _run(data).stdout.decode()
    assert all(
        secret not in repr(note) + text
        for secret in (A, B, C, POD, FRONT, "private-", "tool_call_id", "1735689600")
    )
