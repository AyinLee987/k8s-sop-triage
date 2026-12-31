import pytest

from scripts import cart_selection as s


def test_ties_by_request_order_and_no_reuse():
    assert s.pick([[2, 3, 5]] * 24) == {key: [1, 2] for key in s.METHODS}
    points = [[2, 3, 5]] * 21 + [[6, 4, 10], [1, 10, 11], [5, 11, 16]]
    assert s.pick(points) == {
        "whole": [24, 23],
        "mixed": [24, 22],
        "post": [22, 24],
        "get": [24, 23],
        "separate": [22, 24],
    }


def test_require_full_unfiltered_client_population():
    with pytest.raises(ValueError):
        s.pick([[1, 1, 2]] * 23)
    with pytest.raises(ValueError):
        s.pick([[1, 1, 3]] * 24)
    with pytest.raises(ValueError):
        s.pick([[1, 1, 2, 4]] * 24)


def test_reproduces_locked_windows():
    windows = s.verified()
    assert len(windows) == 8
    for w in windows:
        assert w["whole"][0] == w["mixed"][0]
        assert all(len(set(v)) == 2 for v in w.values())
