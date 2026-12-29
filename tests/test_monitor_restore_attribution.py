"""Budget-at-start, catastrophic first choice, delayed interactions and early stop."""

import pytest

from scripts import monitor_restore_attribution as a


def sample():
    return {
        "pages": [[11, 1, 4], [22, 2, 3], [33, 3, 1]],
        "states": [
            [0, 0, 0],
            [2, 0, 0],
            [1, 0, 0],
            [3, 1, 1],
            [1, 0, 0],
            [3, 0, 0],
            [2, 0, 0],
            [4, 1, 1],
        ],
    }


def test_flat_but_necessary_and_order_independent():
    for p in ((1, 2), (2, 1)):
        record = a.attribute(sample(), p)
        assert record["silent"] == [1] and not record["lost"] and not record["blocked"]
        assert not record["at_stop"] and record["substitute"] is None


def test_first_miss_may_be_irreversible_even_if_second_is_good():
    row = a.attribute(sample(), (3, 1))
    assert row["lost"] == 1 and row["substitute"] == [22, 11]
    assert row["minimum"] == [0, 2, 2, 2]
    assert not row["at_stop"]


def test_early_stop_not_the_last_tool_call():
    first = a.attribute(sample(), (1,))
    assert first["lost"] == 2 and first["at_stop"] and first["substitute"] == [11, 22]
    none = a.attribute(sample(), ())
    assert none["lost"] == 1 and none["at_stop"]


def test_repeat_costs_one_attempt():
    r = a.attribute(sample(), (1, 1))
    assert r["lost"] == 2 and not r["at_stop"]
    assert r["substitute"] == [11, 22]


def test_infeasible_before_first_read_but_partial_gain_possible():
    data = sample()
    data["states"][-1] = [4, 2, 2]
    fail = a.attribute(data, (1, 3))
    assert fail["blocked"] and fail["lost"] is None and fail["partial"] == 2
    assert fail["corrected"] == [1, 1]
    ok = a.attribute(data, (1, 2))
    assert ok["blocked"] and ok["partial"] is None


def test_grid_has_one_sufficient_pair_even_though_one_singleton_is_flat():
    case = a.transfer.archive()["FV07-r3"]
    assert [
        j
        for j in range(256)
        if j.bit_count() <= 2 and case["states"][j][1:] == [36, 38]
    ] == [66]
    assert a.effects(case, (7,))[1:] == a.effects(case, ())[1:]
    assert a.attribute(case, (2, 3))["lost"] == 2
    assert a.attribute(case, (2, 3))["substitute"] == [17, 53]
    assert a.attribute(case, (7, 2))["lost"] is None


def test_tampered_intermediate_output_cannot_be_hidden_by_correct_final():
    d = a.transfer.archive()["FV07-r3"]
    packet = a.trial.prompt_input(d, "N")
    packet["replies"][2] = packet["replies"][0]
    with pytest.raises(ValueError):
        a.replay(d, packet, "N", [17, 53])


def test_all_ledger_paths_and_repaired_paths():
    rows = a.audit()
    assert a.h.digest(rows) == a.DIGEST == a.h.digest(a.h.get(a.DOC))
    s = a.summarize(rows)
    assert (s["total"]["reads"], s["total"]["flat_calls"]) == (93, 48)
    assert s["total"]["blocked"] == 8 and s["total"]["partial_lost"] == 5
    assert s["total"]["misreported"] == 0
    assert s["total"]["exact_lost"] == s["extended"]["exact_lost"] == 2
    assert s["total"]["flat_then_success"] == 2
    assert s["total"]["after_satisfied"] == s["N"]["after_satisfied"] == 39
