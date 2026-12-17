import json
from dataclasses import replace

import pytest
from test_log_request_replay import investigation
from test_visible_failures import CODE, METHOD, MS, PATH, pair

from triage import log_bundle as bundle
from triage import log_preview, retained_requests


def material(*pages, n=1, cap=4096):
    _, bodies, requests = retained_requests.inspect(investigation(*pages))
    return bodies, bundle.prepare(bodies, requests, n, cap=cap)


def pick(source, scope="bridge", schedule="balanced"):
    return bundle.choose(source, scope=scope, schedule=schedule)


def test_failed_pair_is_atomic_even_when_both_halves_lost_a_different_mate():
    bodies, source = material([*pair("a"), *pair("b"), "ok"])
    assert source.pool == {(0, 0), (0, 3)}
    assert not pick(source, "pool").indexes
    for scope in ("bridge", "all"):
        for schedule in bundle.SCHEDULES:
            chosen = pick(source, scope, schedule)
            assert chosen.indexes in (((0, 0), (0, 1)), ((0, 2), (0, 3)))
            assert len(chosen.extract(bodies).encode("utf8")) == chosen.bytes <= 4096


def test_paid_anchor_must_be_one_of_the_selected_rows_not_an_unselected_copy():
    err, done = pair()
    body = [" " * 40 + json.dumps(err), err, done, " " * 40 + json.dumps(done), "tail"]
    _, source = material(body)
    assert source.pool == {(0, 0), (0, 3)}
    assert pick(source, "pool").indexes == ((0, 0), (0, 3))
    assert pick(source, "bridge").indexes in (((0, 0), (0, 2)), ((0, 1), (0, 3)))
    assert pick(source, "all").indexes == ((0, 1), (0, 2))


def test_first_screen_anchor_pays_only_one_line_and_never_reuses_a_different_page():
    err, done = pair()
    bodies, source = material([err, done], [done, "shown"])
    selected = pick(source)
    assert selected.indexes == ((0, 0),)
    assert selected.extract(bodies) == "[p1 l1] " + json.dumps(err)
    _, source = material([err, done], [done, err, "shown"], n=2)
    assert not pick(source).indexes


@pytest.mark.parametrize("scope", bundle.SCOPES)
def test_citation_cost_cannot_be_borrowed_and_no_orphan_can_take_the_last_byte(scope):
    body = [*pair(), "end"]
    _, source = material(body)
    cost = pick(source, scope).bytes
    for cap in (0, 1, cost - 1, cost, cost + 1):
        _, source = material(body, cap=cap)
        selected = pick(source, scope)
        assert len(selected.indexes) == (2 if cap >= cost else 0)
        assert selected.bytes == (cost if cap >= cost else 0)


def test_slow_checkout_does_not_disappear_behind_a_fast_200_shape(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("no reviewer labels in ranking")

    monkeypatch.setattr(log_preview, "log_signals", forbidden)
    checkout = pair("q", **{MS: 453, CODE: 200, PATH: "/cart/checkout", METHOD: "POST"})[1]
    home = pair("h", **{MS: 5, CODE: 200})[1]
    _, source = material([checkout, home])
    assert pick(source).indexes == ((0, 0),)


def test_cross_page_request_slots_are_deduplicated_and_ordered_by_duration():
    slow = pair("a", **{MS: 227, CODE: 200})[1]
    longer = pair("b", **{MS: "453.0", CODE: "200"})[1]
    other = pair("c", **{MS: 226, CODE: 200})[1]
    _, source = material([other, "end"], [slow, "end"], [slow, "end"], [longer, "end"])
    assert pick(source, "all", "requests").indexes == ((1, 0), (3, 0))


def test_only_all_can_select_an_entire_unrepresented_pair():
    body = ["first", *pair(), "last", "tail"]
    _, source = material(body)
    assert source.pool == {(0, 0), (0, 3)}
    assert pick(source, "all").indexes == ((0, 1), (0, 2))
    assert not (set(pick(source, "bridge").indexes) - source.pool)


def test_single_over_budget_group_cannot_block_a_cheaper_fallback():
    err, done = pair()
    err["error"] = "X" * 2000
    _, source = material([err, done, "ok"], ["small", "ok"], cap=500)
    assert pick(source, "all").indexes == ((1, 0),)


def test_empty_or_unaffordable_never_makes_a_citation():
    for bodies in ([], ["one"], ["a\nb"]):
        source = bundle.prepare(bodies, (), 1, cap=0)
        selected = pick(source)
        assert selected.indexes == () and selected.extract(bodies) == ""


@pytest.mark.parametrize("invalid", [None, 1, True, "", [], {}])
def test_invalid_settings(invalid):
    source = bundle.prepare([], (), 1, cap=0)
    with pytest.raises(ValueError):
        pick(source, scope=invalid)
    with pytest.raises(ValueError):
        pick(source, schedule=invalid)


def test_all_retained_sources_are_bound_even_after_ranking():
    bodies, source = material([*pair(), "tail"], ["tiny"])
    selected = pick(source)
    for corrupted in (bodies[::-1], (bodies[0], "not tiny")):
        with pytest.raises(ValueError):
            selected.extract(corrupted)
    with pytest.raises(ValueError):
        replace(selected, indexes=selected.indexes[:1]).extract(bodies)
