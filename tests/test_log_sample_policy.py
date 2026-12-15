"""Policy compiled before reading the blind worlds."""

import json
import re

import pytest

from experiments.log_sample.policy import (
    BUDGET,
    POLICIES,
    Context,
    Page,
    Query,
    choose,
    patterns,
)

CTX = Context(180, 30, 3)
HEAD = Page(4, 40, 3, 0)
TRUNCATED = Page(2, 3, 2, 0)
EMPTY = Page(0, 0, 0, 0)
COMPLETE = Page(3, 3, 2, 1)


def test_shared_start_and_hard_budget():
    for name in POLICIES:
        assert choose(name, CTX, ()) == Query("all", 30, 210, False)
        assert not choose(name, CTX, (HEAD,) * BUDGET)
        assert not choose(name, Context(180, 0, 0), (HEAD,))
    with pytest.raises(ValueError):
        choose("absent", CTX, ())


def test_slow_filter_includes_boundary_and_non_checkout_search_excludes_checkout_only():
    for duration, slow in [
        (179, False),
        (179.99, False),
        (180, True),
        (180.01, True),
        ("00180", True),
        ("19.999", False),
        (199, True),
        (200, True),
        ("999.2", True),
        (1000, True),
        (13487, True),
    ]:
        for order in (False, True):
            row = {"http.req.path": "/cart/checkout" if order else "/cart", "http.resp.took_ms": duration}
            for body in (json.dumps(row), json.dumps(row, separators=(",", ":"))):
                inc, exc = patterns("slow_other")
                assert bool(re.search(inc, body)) == slow
                assert bool(re.search(exc, body)) == order


def test_counterexample_search_then_preserve_budget_or_try_an_earlier_interval():
    assert choose("adaptive", CTX, (HEAD,)) == Query("slow", 0, 180)
    assert choose("adaptive", CTX, (HEAD, TRUNCATED)) == Query("slow_other", 0, 180)
    assert choose("adaptive", CTX, (HEAD, TRUNCATED, EMPTY)) == Query("slow", 0, 90)
    assert not choose("adaptive", CTX, (HEAD, TRUNCATED, COMPLETE))
    assert not choose("adaptive", CTX, (HEAD, COMPLETE))
    assert choose("adaptive", CTX, (HEAD, EMPTY)) == Query("slow", -30, 210)
    assert choose("adaptive", CTX, (HEAD, EMPTY, TRUNCATED)) == Query("slow_other", -30, 210)


def test_controls_and_inclusive_split():
    assert choose("wider", CTX, (HEAD,)) == Query("all", 0, 210)
    assert choose("checkout", CTX, (HEAD,)) == Query("checkout", 0, 180)
    assert choose("split", CTX, (HEAD, HEAD)) == Query("all", 0, 90)
    assert choose("split", CTX, (HEAD, HEAD, EMPTY)) == Query("all", 90, 180)
    assert not choose("split", CTX, (HEAD, COMPLETE))
    assert not choose("slow", CTX, (HEAD, TRUNCATED))
