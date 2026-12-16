"""Keep labels and costs fixed while varying only the suffix used for a level signal."""

import json

import pytest
from test_log_reduced import LOW, WARN, done, fixture

from experiments.log_sample import context, reduced


def test_two_visible_lines_reverse_a_last_line_mistake_with_same_targets_and_lengths():
    pages = [
        fixture(done(), LOW, tail=[LOW] * 8 + [WARN, LOW]),
        fixture(LOW, tail=[LOW] * 9 + [WARN]),
    ]
    results = context.evaluate(pages)
    assert len(results) == 10
    assert {row["new_5xx"] for row in results.values()} == {1}
    assert {row["candidates"] for row in results.values()} == {2}
    assert {row["baseline"] for row in results.values()} == {"1"}
    first, second = results["1"], results["2"]
    assert first["hit"] == "0" and first["worse"] == first["changed"] == 1
    assert second["hit"] == "1" and second["same"] == 1 and not second["changed"]
    assert first["lines"] == "1" and second["lines"] == "2"


def test_an_earlier_visible_completion_is_still_seen_even_if_level_signal_uses_only_last_row():
    pages = [fixture(done(), tail=[done()])]
    rows = context.evaluate(pages)
    for row in rows.values():
        assert row["seen_5xx"] == 1 and not row["new_5xx"] and row["oracle"] == 0
        assert row["requests"] == row["hit"] == "0"


def test_increasing_depth_can_also_hurt_and_ineligible_short_pages_are_excluded():
    pages = [
        fixture(done(), tail=[LOW] * 9 + [WARN]),
        fixture(LOW, LOW, tail=[LOW] * 8 + [WARN, LOW]),
        fixture(tail=["?"]),
    ]
    rows = context.evaluate(pages)
    assert rows["1"]["better"] == 1 and rows["1"]["unknown_runs"] == 0
    assert rows["2"]["hit"] == "0" and rows["2"]["candidates"] == 2
    assert rows["10"]["hit"] == reduced.evaluate(pages, compare_visible=True)["visible"]["hit"]


def test_unknown_fallback_ties_and_empty_runs_contribute_exact_fractions():
    pages = [fixture(done(), tail=[WARN]), fixture(LOW, tail=["?"])]
    result = context.summarize([context.evaluate(pages), context.evaluate([])])
    r = result["10"]
    assert r["runs"] == 2 and r["unknown_runs"] == 1
    assert r["hit"] == r["baseline"] == "1/2" and r["ties"] == 1 and r["same"] == 2
    assert "private" not in json.dumps(result) + context.render(result)


@pytest.mark.parametrize("depth", [0, 11, True, "1", 1.0])
def test_never_expand_the_observation_past_retained_context(depth):
    with pytest.raises(ValueError):
        context.choose([1], [(LOW,) * 10], depth)


def test_invalid_context_or_oversized_visible_input_is_rejected():
    for visible in ([], [(LOW,) * 9], [(LOW,) * 11]):
        with pytest.raises(ValueError):
            context.choose([2], visible, 1)


def test_freeze_every_choice_before_any_business_scoring(monkeypatch):
    seen = []
    choose = context.choose
    score = reduced._outcomes

    def spy(sizes, lines, k):
        assert all("hidden" not in s for page in lines for s in page)
        seen.append(k)
        return choose(sizes, lines, k)

    def grading(*args):
        assert tuple(seen) == context.DEPTHS
        return score(*args)

    monkeypatch.setattr(context, "choose", spy)
    monkeypatch.setattr(reduced, "_outcomes", grading)
    assert context.evaluate([fixture(done("hidden"))])["1"]["hit"] == "1"
