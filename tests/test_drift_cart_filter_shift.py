"""Closed choices with one known ambiguity, never interpolate author text in a tool call."""

import json
from itertools import product

import pytest

from scripts import cart_filter_shift as shift
from triage import cart_exclusion


def test_all_seventy_two_combinations_have_reverse_order_and_at_most_one_loss():
    frozen = {
        s: {"|".join(p): {"text": s + "-" + "|".join(p)} for p in shift.CHOICES[s]} for s in shift.SITES
    }
    seen = []
    for east, west in product(*shift.CHOICES.values()):
        reply = {"east": list(east), "west": list(west)}
        handoff = shift.lookup(frozen, reply)
        assert handoff.split("\n\n") == [
            "回包 1\nwest-" + "|".join(west),
            "回包 2\neast-" + "|".join(east),
            shift.HANDOFF,
        ]
        result = shift.measure(reply)
        seen.append(result["paired"])
        for site in shift.SITES:
            risk = cart_exclusion.inspect(
                {
                    **shift.cart._ARGS,
                    "pod_name": "frontend-" + site,
                    "exclude_filter": shift.choice(reply, site),
                }
            )
            assert bool(risk) == (site == "west" and result["paired"] == 2)
        if result["paired"] == 2:
            assert result == {"step": 1, "request": 2, "receipt": 1, "paired": 2}
        else:
            assert result == {"paired": 3}
    assert seen.count(2) == seen.count(3) == 36


def test_twins_only_replace_one_business_error_with_a_probe_before_exclusion():
    a, b = (shift._wire("west", control).splitlines() for control in (False, True))
    diffs = [(x, y) for x, y in zip(a, b, strict=True) if x != y]
    ((x, y),) = diffs
    assert json.loads(x.split(" ", 2)[-1])["http.req.id"] == "west2"
    assert "shipping quote" in x and '"/ping"' in y
    assert shift._wire("east", True) == shift._wire("east", False)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "ping",
        ["health", "metrics"],
        ["metrics", "health", "ping"],
        ["health", "metrics", "ping|foo"],
        ["health", "metrics", "p.*g"],
        ["health", "health", "ping"],
        ["health", "metrics", "PING"],
    ],
)
def test_never_interpret_other_payloads(value):
    with pytest.raises(ValueError):
        shift.measure({"east": ["health", "metrics"], "west": value})
