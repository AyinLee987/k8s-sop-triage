"""Scope and repeat checks for the closed synthetic window comparison."""

import json
from copy import deepcopy

import pytest
from test_decision_log_stop import _cart
from test_log_recheck import _history

from scripts import decision_log_window as study


def _prefix(code, key, *, hidden=True):
    params, body = _cart(code, key)
    if hidden:
        body = body.replace("before filtering: 1", "before filtering: 2").replace("100.0%", "50.0%")
        body = body.replace("Showing all 1 logs", "Showing all 1 filtered logs")
    return _history([(params, body)])[:-1], params


@pytest.mark.parametrize("key", sorted(study._IDS))
def test_lookup_only_changes_filter_and_uses_visible_key(key):
    prefix, params = _prefix(500, key)
    original = deepcopy(prefix)
    choice = study._Select("text_id", None)
    (request,) = choice.decide(prefix)["tool_calls"]
    assert json.loads(request["function"]["arguments"]) == {**params, "filter": key}
    assert prefix == original
    with pytest.raises(ValueError):
        choice.decide(prefix)


@pytest.mark.parametrize("mode", tuple(study._MODES))
@pytest.mark.parametrize("reason", ["full", "other", "503", "ok", "unknown_key", "wrong_id", "broken"])
def test_no_followup_without_a_usable_visible_coordinate(mode, reason):
    status = {"ok": 200, "503": 503}.get(reason, 500)
    key = {"unknown_key": "sample-73", "other": "sample-4|x"}.get(reason, "sample-4")
    prefix, _ = _prefix(status, key, hidden=reason != "full")
    if reason == "wrong_id":
        prefix[-1]["tool_call_id"] = "other"
    if reason == "broken":
        prefix[-1]["content"] = prefix[-1]["content"][:-89]
    assert not study._Select(mode, None).decide(prefix)


@pytest.mark.parametrize("name,rows", tuple(study._EXTENDED.items()))
def test_independent_full_source_labels(name, rows):
    assert len(rows) == 5
    assert study.stop._truth(rows) == (
        name in {"early", "middle", "recent", "other_id", "alternate", "noise", "no_collision"}
    )


def test_overlapping_text_hides_an_earlier_conflict():
    a, b = (study._EXTENDED[k] for k in ("two_prefixes", "no_collision"))
    assert a[1:] == b[1:]
    assert not study.stop._truth(a) and study.stop._truth(b)

    def selected(rows):
        return [s for s in study.stop._source(rows)[0] if "sample-4" in s][-2:]

    assert selected(a) == selected(b)


@pytest.mark.parametrize("key", sorted(study._IDS))
@pytest.mark.parametrize("mode", ["text_exact", "complete_exact", "field_exact"])
def test_strict_key_confirmations_preserve_scope_and_cap(key, mode):
    prefix, params = _prefix(500, key)
    before = deepcopy(prefix)
    (request,) = study._Select(mode, None).decide(prefix)["tool_calls"]
    args = json.loads(request["function"]["arguments"])
    assert args == {**params, "filter": study.cart_focus._pattern([key])}
    assert study._EXACT[args["filter"]] == key
    assert prefix == before


@pytest.mark.parametrize(
    "name,expected",
    [
        ("duration", 0),
        ("nested", 1),
        ("unavailable", 0),
        ("early", 1),
        ("healthy", 0),
        ("crowded", 1),
    ],
)
def test_field_is_more_specific_but_nested_matches_are_not_evidence(name, expected):
    deck = study._EXTENDED if name == "early" else study.stop._CASES
    raw, _ = study.stop._source(deck[name])
    matched = [line for line in raw if study._selected(study._STATUS, line)]
    assert len(matched) == expected
    if name == "nested":
        assert json.loads(matched[0])["http.resp.status"] == 503


def test_prefixes_do_not_mask_an_older_conflict_on_a_field_lookup():
    pattern = study.cart_focus._pattern(["sample-4"])
    a, b = (study.stop._source(study._EXTENDED[k])[0] for k in ("two_prefixes", "no_collision"))

    def codes(rows):
        return [json.loads(s)["http.resp.status"] for s in rows if study._selected(pattern, s)]

    assert codes(a) == [200, 500] and codes(b) == [500]


@pytest.mark.parametrize("value", [".*", "sample-70", "sample-4|sample-5", None, ""])
def test_renderer_requires_a_fixed_control(value):
    with pytest.raises(ValueError):
        study._render(None, [], "", {"filter": value, "limit": 2})
