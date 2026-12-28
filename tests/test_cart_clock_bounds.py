from itertools import product

import pytest

from scripts.cart_clock_bounds import judge

LIMIT = 180_000_000


@pytest.mark.parametrize(
    "total, detail, add, visible, bounded",
    [
        (2 * LIMIT, LIMIT, LIMIT, (True, True), (True, True)),
        (3 * LIMIT, LIMIT - 1, LIMIT - 1, (False, False), (False, False)),
        (2 * LIMIT, LIMIT + 1, LIMIT - 1, (True, False), (True, False)),
        (LIMIT - 1, None, None, (None, None), (False, False)),
        (LIMIT, None, None, (None, None), (None, None)),
        (2 * LIMIT - 1, LIMIT, None, (True, None), (True, False)),
        (2 * LIMIT, None, LIMIT, (None, True), (None, True)),
        (2 * LIMIT + 1, None, LIMIT, (None, True), (None, True)),
        (LIMIT, None, LIMIT, (None, True), (False, True)),
        (12 * LIMIT, 1, None, (False, None), (False, None)),
    ],
)
def test_boundaries(total, detail, add, visible, bounded):
    assert judge(total, detail, add) == visible
    assert judge(total, detail, add, bounds=True) == bounded


@pytest.mark.parametrize("position", range(3))
@pytest.mark.parametrize(
    "bad", [False, True, -1, 0, 1.0, float("inf"), float("nan"), "1", []]
)
def test_invalid_duration(position, bad):
    values = [10, 1, 1]
    values[position] = bad
    with pytest.raises(ValueError):
        judge(*values)


@pytest.mark.parametrize("args", [(None,), (5, 6), (5, None, 6), (5, 3, 3)])
def test_invalid_span(args):
    with pytest.raises(ValueError):
        judge(*args, bounds=True)


@pytest.mark.parametrize("bad", [0, 1, None, "False"])
def test_invalid_mode(bad):
    with pytest.raises(ValueError):
        judge(1, bounds=bad)


def test_exhaustive_serial_spans_and_visibility():
    # Enumerate actual timelines before hiding either, both or neither call.
    step = 30_000_000
    for total in range(2 * step, 16 * step + 1, step):
        for detail in range(step, total, step):
            for add in range(step, total - detail + 1, step):
                truth = (detail >= LIMIT, add >= LIMIT)
                for show in product((False, True), repeat=2):
                    d = detail if show[0] else None
                    a = add if show[1] else None
                    visible = judge(total, d, a)
                    bounded = judge(total, d, a, bounds=True)
                    for i in range(2):
                        if show[i]:
                            assert visible[i] is bounded[i] is truth[i]
                        else:
                            assert visible[i] is None
                            assert bounded[i] is None or bounded[i] is truth[i] is False
