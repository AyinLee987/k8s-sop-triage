from copy import deepcopy

import pytest

from scripts import cart_probe_handoff as t


def case(c=5, r=0, b=24):
    def route(n):
        return {
            "bucket": n is not None,
            "success": 5,
            "slow": n,
            "failed": 0,
            "unknown": 0,
        }

    return {
        "layout": "two_pods",
        "identity_ok": True,
        "window_ok": True,
        "business": {"n": 24, "slow": b},
        "cart": route(c),
        "redis": route(r),
    }


@pytest.mark.parametrize(
    ("a", "b", "expected", "next_step"),
    [
        (5, 0, "cart_only", "cart"),
        (0, 5, "redis_only", "redis"),
        (4, 1, "cart_only", "cart"),
        (1, 4, "redis_only", "redis"),
        (5, 5, "both_slow", "both"),
        (0, 0, "both_fast", "both"),
        (1, 1, "both_fast", "both"),
        (4, 4, "both_slow", "both"),
        (3, 5, "unknown", "redis"),
        (2, 0, "unknown", "both"),
        (5, None, "unknown", "cart"),
        (None, 5, "unknown", "redis"),
        (None, 0, "unknown", "both"),
        (None, None, "unknown", "both"),
    ],
)
def test_probe_comparison_and_next_action(a, b, expected, next_step):
    assert t.rule(case(a, b)) == {
        "business": "slow",
        "comparison": expected,
        "action": next_step,
        "any_slow": "yes",
        "network": "unknown",
    }


@pytest.mark.parametrize(
    ("b", "expected", "any_slow"),
    [
        (0, "fast", "no"),
        (1, "fast", "yes"),
        (4, "fast", "yes"),
        (5, "mixed", "yes"),
        (19, "mixed", "yes"),
        (20, "slow", "yes"),
    ],
)
def test_any_is_not_the_bulk(b, expected, any_slow):
    row = t.rule(case(0, 0, b))
    assert row["business"] == expected
    assert row["any_slow"] == any_slow
    assert row["action"] == ("both" if b else "hold")


def test_two_witnesses_even_if_visible_slow():
    page = case(None, 5)
    orig = deepcopy(page)
    assert t.compatible(page) == {"redis_only", "both_slow"}
    assert page == orig
    assert t.compatible(case(0, None)) == {"both_fast", "redis_only"}
    assert len(t.compatible(case(None, None))) == 4


def test_first_error_and_inaction_are_separate():
    page = case(0, 5)
    item = {**t.rule(page), "reason": "采样", "action": "both"}
    assert t.score(page, item, contradiction=False) == {
        "first": "none",
        "errors": [],
        "action_match": False,
    }
    assert t.score(page, item, contradiction=True)["first"] == "reason"
    item.update(comparison="cart_only", network="cart", first="business")
    scored = t.score(page, item, contradiction=True, review=True)
    assert scored["errors"] == ["comparison", "network", "reason"]
    assert scored["first"] == "comparison"
    assert "已有一份" not in t.prompt(page)
    with pytest.raises(ValueError):
        t.prompt(page, item)
    del item["first"]
    assert t.prompt(page, item).startswith(t.prompt(page))


@pytest.mark.parametrize(
    "update",
    [{"reason": ""}, {"action": "wait"}, {"first": "none"}, {"any_slow": True}],
)
def test_reject_incomplete_and_unexpected(update):
    item = {**t.rule(case()), "reason": "已核", **update}
    with pytest.raises(ValueError):
        t.validate(item)
    with pytest.raises(ValueError):
        t.score(case(), {**t.rule(case()), "reason": "另核"}, contradiction=None)


def test_never_use_hidden_arm_or_window_to_split_equal_prompts(monkeypatch):
    table = {
        (i, arm): page
        for i in range(1, 10)
        for arm, page in zip(
            "ABCR",
            (case(None, None), case(), case(None, 0), case(5, None)),
            strict=True,
        )
    }
    table[0, "B"] = case(0, 0)
    monkeypatch.setattr(t.pages, "pages", lambda: table)
    groups = t.batch()
    assert sorted(len(g["sources"]) for g in groups) == [1, 9, 9, 9, 9]
    digests = [t.h.digest(t.prompt(g["page"])) for g in groups]
    assert digests == sorted(digests)
    table[1, "C"] = case()
    with pytest.raises(ValueError, match="mask"):
        t.batch()
    del table[1, "C"]
    with pytest.raises(ValueError, match="incomplete"):
        t.batch()


def test_all_published_projections_can_be_recomputed():
    data = t.pages.pages()
    groups = t.batch()
    assert len(data) == sum(len(g["sources"]) for g in groups) == 37
    for (window, arm), page in data.items():
        if arm == "B":
            assert t.compare(page) in {"cart_only", "redis_only", "both_fast"}
            continue
        assert window > 0
        assert t.compare(page) == "unknown"
        options = t.compatible(page)
        assert len(options) >= 2 and t.compare(data[window, "B"]) in options
    counterexample = t.rule(data[0, "B"])
    assert counterexample["comparison"] == "both_fast"
    assert (
        counterexample["network"] == "unknown" and counterexample["any_slow"] == "yes"
    )
