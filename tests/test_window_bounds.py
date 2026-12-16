"""Classify concrete timelines first, then ask whether all possible endpoints agree."""

from itertools import product

import pytest

from triage import window_exposure as window

MS = 1_000_000
SLOW = 180 * MS


def oracle(elapsed, ms, slack):
    kinds = set()
    needs_before = []
    for shift, remainder in product((-slack, slack), (0, MS - 1)):
        end = elapsed + shift
        duration = ms * MS + remainder
        start = end - duration
        kinds.add("early" if end < 0 else "inside" if start >= 0 else "crossing")
        # Could the part from the window start onward alone reach the slow threshold?
        inside_duration = end - max(0, start)
        needs_before.append(end >= 0 and inside_duration < SLOW <= duration)
    kind = kinds.pop() if len(kinds) == 1 else "uncertain"
    return kind, all(needs_before)


@pytest.mark.parametrize("ms", [0, 1, 179, 180, 181, 2**63 - 1])
@pytest.mark.parametrize("slack", [0, 1, MS - 1, 5 * MS, 2**80 + 1])
def test_both_clock_offsets_and_truncation_extremes(ms, slack):
    boundaries = (0, ms * MS, ms * MS + MS - 1, SLOW)
    for edge, shift, offset in product(boundaries, (-slack, slack), (-1, 0, 1)):
        elapsed = edge - shift + offset
        result = window.classify(elapsed, ms, slack)
        assert type(result) is tuple and type(result[1]) is bool
        assert result == oracle(elapsed, ms, slack), (elapsed, ms, slack)


def test_default_clock_distinguishes_crossing_from_needing_the_pre_window_time():
    assert window.classify(-1, 180) == ("early", False)
    assert window.classify(0, 179) == ("crossing", False)
    assert window.classify(SLOW - 1, 180) == ("crossing", True)
    assert window.classify(SLOW, 181) == ("crossing", False)
    assert window.classify(SLOW, 180) == ("uncertain", False)
    assert window.classify(SLOW + MS - 1, 180) == ("inside", False)


@pytest.mark.parametrize("bad", [True, False, 1.0, "1", None, [], {}])
def test_each_input_must_be_a_native_integer(bad):
    for args in ((bad, 180, 0), (0, bad, 0), (0, 180, bad)):
        with pytest.raises(ValueError):
            window.classify(*args)


@pytest.mark.parametrize("args", [(0, -1, 0), (0, 2**63, 0), (0, 180, -1)])
def test_bad_duration_or_clock_bound(args):
    with pytest.raises(ValueError):
        window.classify(*args)
