"""Exhaustive observations of nine hand-written, isolated checkout histories."""

from collections import defaultdict
from itertools import product

import pytest

from triage.journey_evidence import infer

# HTTP failure, starting quantities, add committed, purchased quantities, charged cents.
# Write out the outcomes independently of the inference code and its price calculation.
HISTORIES = (
    ("POST", (0, 0), False, (0, 0), 200),
    ("POST", (0, 0), True, (2, 0), 1234),
    ("GET", (0, 0), True, (2, 0), 1234),
    ("POST", (2, 0), False, (2, 0), 1234),
    ("POST", (2, 0), True, (4, 0), 2268),
    ("GET", (2, 0), True, (4, 0), 2268),
    ("POST", (0, 2), False, (0, 2), 1234),
    ("POST", (0, 2), True, (2, 2), 2268),
    ("GET", (0, 2), True, (2, 2), 2268),
)


def external(values):
    return [list(v) if isinstance(v, tuple) else v for v in values]


def test_every_mask_and_every_contradiction_between_individually_legal_values():
    possible = defaultdict(set)
    for history in HISTORIES:
        for mask in product((False, True), repeat=5):
            visible = tuple(v if shown else None for v, shown in zip(history, mask))
            possible[visible].add((history[0], history[2], history[3]))

    domains = [(None, *dict.fromkeys(values)) for values in zip(*HISTORIES)]
    for key in product(*domains):
        args = external(key)
        if key not in possible:
            with pytest.raises(ValueError):
                infer(*args)
        else:
            # Treat the entire order as a single fact, even if one quantity is known.
            common = [col[0] if len(set(col)) == 1 else None for col in zip(*possible[key])]
            answer = infer(*args)
            assert type(answer) is list and answer == external(common), key
            assert answer[1] is common[1]
            if answer[2] is not None:
                assert type(answer[2]) is list and all(type(n) is int for n in answer[2])
        assert args == external(key)


def test_identical_order_can_be_a_new_add_or_an_unchanged_old_basket():
    assert infer("POST", None, None, [2, 0], 1234) == ["POST", None, [2, 0]]
    assert infer("POST", [2, 0], None, [2, 0], 1234) == ["POST", False, [2, 0]]
    assert infer("POST", [0, 0], None, [2, 0], 1234) == ["POST", True, [2, 0]]


def test_equal_prices_can_hide_different_items_even_when_the_add_is_certain():
    assert infer(None, None, None, None, 1234) == [None, None, None]
    assert infer("GET", None, None, None, 2268) == ["GET", True, None]
    assert infer(None, None, None, None, 200) == ["POST", False, [0, 0]]


@pytest.mark.parametrize(
    ("index", "bad"),
    [
        (0, ["post", "GET ", "PUT", 0, []]),
        (1, [(2, 0), [0], [2, 0, 0], [2, 2], [False, 0], [0, 2.0], [0, "2"]]),
        (2, [0, 1, 0.0, "true", []]),
        (3, [(2, 0), [], [0, 4], [2, -2], [2.0, 0], [0, False], [2, None]]),
        (4, [1234.0, "1234", True, 0, -1, 1235, {}]),
    ],
)
def test_invalid_input_is_not_missing_evidence(index, bad):
    for value in bad:
        args = [None] * 5
        args[index] = value
        with pytest.raises(ValueError):
            infer(*args)
