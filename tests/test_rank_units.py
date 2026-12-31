import pytest

from scripts import rank_units as t


def examine(disk, other, factor=1):
    np = pytest.importorskip("numpy")
    a = np.array([[x, i, 1] for i, x in enumerate(disk)], dtype=float)
    b = np.array([[x, i + 15, i] for i, x in enumerate(other)], dtype=float)
    return t.contrast(["a_diskio", "b_cpu", "c_diskio"], a, b, factor)


def test_zero_iqr_but_not_constant_changes_leader():
    args = ([0, 0, 0, 0, 2], [1, 2, 6, 20, 100])
    base = examine(*args)
    small = examine(*args, factor=1 / 1024)
    assert base["zero"] == [0] and base["flat_then_varies"] == 1
    assert base["boards"]["raw"][0] == [0, 100]
    assert small["boards"]["raw"][0][0] == 1
    assert small["boards"]["std"] == base["boards"]["std"]
    assert small["boards"]["both"] == base["boards"]["raw"]
    assert len(small["boards"]["drop"]) == 1
    assert not small["switched"]


def test_crossing_machine_threshold_needs_consistent_cutoff():
    args = ([0, 1e-13, 2e-13, 3e-13, 4e-13], [1, 2, 3, 4, 5])
    first = examine(*args)
    second = examine(*args, factor=1 / 1024)
    assert not first["small"] and second["small"] == second["switched"] == [0]
    assert second["boards"]["denominator"] != first["boards"]["raw"]
    assert second["boards"]["both"] == first["boards"]["raw"]


def test_summary_has_only_valid_board_pointers():
    data = t.verified()
    for r in data.values():
        for arm in t.FACTORS:
            assert set(r["scales"][arm]["links"]) == set(t.METHODS)
            for method in t.METHODS:
                board = t.board(r, arm, method)
                assert len(board) == len({x["name"] for x in board}) <= 20
                assert sorted(board, key=lambda v: -v["score"]) == board
