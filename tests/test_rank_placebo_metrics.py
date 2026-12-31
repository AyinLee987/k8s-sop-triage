"""R382 synthetic pairs. No archive access."""

import json
from fractions import Fraction
from itertools import combinations

import pytest

from scripts.rank_placebo_metrics import measure


def _choice(service, dispatch="send"):
    return {"service": service, "dispatch": dispatch}


def _sample():
    def row(old, extra):
        return {"service": "ok", "first": old.copy(), "plain": old, "extra": extra}

    cases = {
        "a": row(_choice("x"), _choice("ok")),
        "b": row(_choice("y"), _choice("ok")),
        "c": row(_choice("ok", "hold"), _choice("z")),
        "d": row(_choice("ok"), _choice("ok")),
        "e": row(_choice("ok"), _choice("ok")),
    }
    queues = {
        "priority": ["d", "e"],
        "repeat": ["b", "a"],
        "before": ["a", "e"],
        "after": ["d", "b"],
        "redis": ["d", "a"],
        "original": ["a", "c"],
        "disjoint": ["c", "e"],
    }
    return cases, queues


def test_swap_credits_only_entered_gains_and_uses_original_service():
    result = measure(*_sample())
    assert json.loads(json.dumps(result)) == result
    assert result["decision"]["advance"]
    assert result["decision"]["gain_services"] == ["x", "y"]
    assert result["old_wrong"] == ["a", "b"]
    main = result["plain"]["methods"]["repeat"]
    assert main["entered"] == main["gain"] == main["fixed_wrong"] == ["a", "b"]
    assert main["displaced"] == ["d", "e"]
    assert main["net"] == 2 and main["hits"] == 5 and main["send_right"] == 4
    assert main["send_wrong"] == 0 and main["hold"] == 1


def test_each_fallback_uses_its_own_reference_and_tracks_held_corrections():
    cases, queues = _sample()
    cases["a"]["plain"] = _choice("ok", "hold")
    cases["b"]["extra"] = _choice("ok", "hold")
    result = measure(cases, queues)
    main = result["plain"]["methods"]["repeat"]
    assert main["gain"] == ["b"]
    assert main["fixed_wrong"] == []
    assert main["withdrawn_wrong"] == ["b"]
    assert main["vs_first"]["fixed_wrong"] == ["a"]
    assert main["old_wrong"]["b"] == {
        "hit": True,
        "selected": True,
        "send": False,
        "service": "ok",
    }
    assert result["first"]["methods"]["repeat"]["gain"] == ["a", "b"]
    assert not result["decision"]["advance"]


def test_displacement_can_gain_or_create_a_new_wrong_send():
    cases, queues = _sample()
    cases["d"]["extra"] = _choice("other", "hold")
    cases["e"]["plain"] = _choice("other")
    result = measure(cases, queues)
    main = result["plain"]["methods"]["repeat"]
    assert main["gain"] == ["a", "b", "d"]
    assert main["loss"] == main["new_wrong"] == ["e"]
    assert main["hold_to_wrong"] == []
    assert result["decision"]["entered_gains"] == ["a", "b"]
    assert not result["decision"]["advance"]
    disjoint = result["plain"]["methods"]["disjoint"]
    assert disjoint["hold_to_wrong"] == ["c"]


@pytest.mark.parametrize(
    "gate", ["cross_service", "distinct_redis", "beats_before", "beats_after"]
)
def test_single_origin_redis_shortcut_and_tied_controls_veto(gate):
    cases, queues = _sample()
    if gate == "cross_service":
        cases["b"]["first"] = _choice("x")
    else:
        queues[gate.split("_")[-1]] = ["a", "b"]
    decision = measure(cases, queues)["decision"]
    assert not decision["gates"][gate] and not decision["advance"]


def _count(row, field):
    if field.startswith("first_"):
        return len(row["vs_first"][field[6:]])
    value = row[field]
    return len(value) if isinstance(value, list) else value


def test_exact_random_expectations_match_enumerating_all_subsets():
    cases, queues = _sample()
    cases["e"]["plain"] = _choice("other")
    report = measure(cases, queues)
    for fallback in ("first", "plain"):
        actual = [
            measure(cases, {**queues, "original": list(subset)})[fallback]["methods"][
                "original"
            ]
            for subset in combinations(cases, 2)
        ]
        for field, ratio in report[fallback]["random"].items():
            total = sum(_count(row, field) for row in actual)
            assert Fraction(*ratio) == Fraction(total, len(actual))


@pytest.mark.parametrize("bad", [["a"], ["a", "a"], ["a", "outside"]])
def test_invalid_queues(bad):
    cases, queues = _sample()
    with pytest.raises(ValueError):
        measure(cases, {**queues, "before": bad})


def test_incomplete_ticket_rejected_even_if_not_selected():
    cases, queues = _sample()
    cases["e"]["first"] = None
    with pytest.raises(ValueError):
        measure(cases, queues)
