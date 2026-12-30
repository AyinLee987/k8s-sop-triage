"""R295. Synthetic orders exercise the preregistered two-clock rules."""

import json
from copy import deepcopy

import pytest

from scripts import mail_phase_score as score

MS = 1_000_000


def orders():
    # Each side runs through two complete blocks per stage, interleaved by seq.
    rows = []
    for stage in (1, 2, 3):
        for i, arm in enumerate(("N", "C", "E", "R", "CE", "CR") * 2):
            cart = {"C": 185, "CE": 92, "CR": 92}.get(arm, 0)
            mail = {"R": 185, "E": 185, "CE": 93, "CR": 93}.get(arm, 0)
            for j, side in enumerate(("A", "B")):
                rows.append(
                    {
                        "stage": stage,
                        "seq": 2 + i * 2 + j,
                        "side": side,
                        "arm": arm,
                        "paid_ns": (cart + mail + 4) * MS,
                        "tail_ns": ((mail if "R" in arm else 0) + 1) * MS,
                        "cart_ns": (cart + 1) * MS,
                        "mail_ns": (mail + 1) * MS,
                    }
                )
    return rows


def test_complete_grid_and_true_phase_counts():
    rows = orders()
    original = deepcopy(rows)
    result = score.summarize(rows)
    assert original == rows
    assert result == score.summarize(reversed(rows))
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result["n"] == 72 and result["negative_tail"] == 0
    assert result["primary_ms"] == 50
    main, high = (result["thresholds"][k] for k in ("50", "100"))
    # At 100 ms the 94 ms return tail of CR also counts as fast.
    assert main["overall"]["slow_fast"] == 36
    assert high["overall"]["slow_fast"] == 48
    for view in (main, high):
        assert view["gate"]["passed"]
        assert view["gate"]["required_per_cell"] == 5
        assert view["overall"]["controls"] == 12
        assert view["arms"]["E"]["A"]["wrong"] == 12
        assert view["arms"]["E"]["A"]["missed"] == 12
        assert view["arms"]["E"]["A_prime"]["unknown"] == 12
        assert view["arms"]["E"]["A_prime"]["wrong"] == 0
        assert view["arms"]["CR"]["A"]["missed_points"] == 12
        assert view["arms"]["CR"]["A"]["wrong_points"] == 0
        assert view["overall"]["A"]["exact"] == 36
        assert view["overall"]["A_prime"]["exact"] == 24
        for side in ("A", "B"):
            assert view["sides"][side]["overall"]["n"] == 36
            assert all(g["n"] == 6 for g in view["sides"][side]["arms"].values())
    assert main["overall"]["B"]["exact"] == 72
    assert high["overall"]["B"]["exact"] == 48
    assert high["overall"]["B"]["unknown"] == 24
    assert high["overall"]["B"]["missed_points"] == 0
    assert high["overall"]["B"]["missed_points_including_unknown"] == 48


@pytest.mark.parametrize("cutoff", [50 * MS, 100 * MS])
def test_integer_threshold_inclusive_and_order_of_decisions(cutoff):
    t = cutoff
    assert score.log_only(t - 1, 0, t) == "N"
    assert score.log_only(t, t - 1, t) == "C"
    assert score.cautious(t, t - 1, t) is None
    assert score.cautious(t, t, t) == "R"
    assert score.measured(t, 0, t - 1, t - 1, t) is None
    assert score.measured(t, 0, t, t - 1, t) == "C"
    assert score.measured(t, t - 1, t - 1, t, t) == "E"
    assert score.measured(2 * t, t - 1, t, t, t) == "CE"
    assert score.measured(2 * t, t, t, t, t) == "CR"


def test_negative_cross_clock_delta_stays_in_range_but_never_in_shape_or_decisions():
    rows = orders()
    rows[2]["tail_ns"] = -1
    rows[14]["tail_ns"] = 0
    rows[26]["tail_ns"] = 0
    result = score.summarize(rows)
    assert result["negative_tail"] == 1
    for view in result["thresholds"].values():
        c = view["sides"]["A"]["arms"]["C"]
        assert c["tail_ns"] == {"min": -1, "median": MS / 2, "max": MS}
        assert c["negative_tail"] == 1 and c["slow_fast"] == 5
        for method in ("A", "A_prime", "B"):
            assert c[method]["unknown"] == (6 if method == "A_prime" else 1)
        assert view["gate"]["passed"]


@pytest.mark.parametrize("field", ["paid_ns", "mail_ns"])
def test_gate_cannot_pool_weak_cell_or_require_same_five_orders(field):
    rows = orders()
    e = [r for r in rows if r["side"] == "B" and r["arm"] == "E"]
    e[0]["paid_ns"] = 49 * MS
    e[1]["mail_ns"] = 49 * MS
    gate = score.summarize(rows)["thresholds"]["50"]["gate"]
    assert gate["passed"]
    assert gate["cells"]["B"]["E"] == {
        "n": 6,
        "slow_fast": 5,
        "B_exact": 5,
        "passed": True,
    }
    e[2][field] = 49 * MS
    view = score.summarize(rows)["thresholds"]["50"]
    assert view["arms"]["E"]["slow_fast"] >= 10
    assert view["arms"]["E"]["B"]["exact"] >= 10
    assert not view["gate"]["cells"]["B"]["E"]["passed"]
    assert not view["gate"]["passed"]


def test_control_false_alarm_and_wrong_phase_counts():
    rows = orders()
    rows[0].update(paid_ns=120 * MS, cart_ns=50 * MS, mail_ns=50 * MS)
    result = score.summarize(rows)["thresholds"]
    normal = result["50"]["arms"]["N"]
    assert normal["A"]["control_fp"] == normal["B"]["control_fp"] == 1
    assert normal["B"]["wrong_points"] == 2 and normal["B"]["wrong"] == 1
    assert normal["A_prime"]["control_fp"] == 0
    assert result["100"]["overall"]["B"]["control_fp"] == 0
    assert result["100"]["arms"]["N"]["B"]["unknown"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"stage": True},
        {"stage": 4},
        {"seq": 1},
        {"seq": 26},
        {"seq": 3},
        {"side": "B"},
        {"side": "X"},
        {"arm": "C"},
        {"arm": "ER"},
        {"cart_ns": 0.1},
        {"paid_ns": -1.0},
        {"tail_ns": False},
        {"cart_ns": -1},
        {"mail_ns": -1},
        {"slept_ns": 1},
    ],
)
def test_reject_invalid_row_or_assignment(changes):
    rows = orders()
    rows[0].update(changes)
    with pytest.raises(ValueError):
        score.summarize(rows)


def test_no_silent_drops_or_cross_block_exchange():
    rows = orders()
    with pytest.raises(ValueError):
        score.summarize(rows[:-1])
    rows[0]["arm"], rows[14]["arm"] = rows[14]["arm"], rows[0]["arm"]
    with pytest.raises(ValueError):
        score.summarize(rows)
