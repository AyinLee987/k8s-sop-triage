import pytest

from scripts import history_deadline as d


def sample():
    return d.h.get(d.ROOT / "HISTORY_DEADLINE.json")


def test_issue_order_does_not_determine_last_finish_or_success():
    s = d.seat(
        [[1, 599800, 300, False], [2, 599850, 20, True]], 601, 2, 1, True, True, []
    )
    assert s["last"] == 600100 and s["tail"] == 900 and s["ok"] == 599870
    a = d.cutoff({("A", "a"): s}, 600)
    assert a["tool"] == [1, 1] and a["successful"] == [0, 0]


def test_threshold_excludes_early_finish_and_deduplicates_scenes():
    rows = {}
    for i, t in enumerate((600, 601, 720)):
        rows["A", str(i)] = d.seat(
            [[1, 599900, 100, True]], t, 1, 0, i != 2, i != 2, []
        )
    assert d.cutoff(rows, 600)["timer"] == [2, 1]
    assert d.cutoff(rows, 600)["tool"] == [2, 1]
    assert d.cutoff(rows, 601)["no_tool_submit"] == [0, 0]
    assert d.cutoff(rows, 599)["timer"] == [3, 1]


@pytest.mark.parametrize(
    "bad",
    [
        [2, 100, 5, True],
        [1, -1, 5, True],
        [1, 15, -1, True],
        [1, 600000, 1, True],
        [1, 0.5, 1, True],
        [1, 0, 1, 0],
        [1, 0, 1, False],
    ],
)
def test_reject_inconsistent_calls(bad):
    with pytest.raises(ValueError):
        d.seat([bad], 600, 1, 0, True, True, [])


@pytest.mark.parametrize("end,passed", [(720, True), (710, False)])
def test_timeout_has_fixed_end_and_no_pass(end, passed):
    with pytest.raises(ValueError):
        d.seat([[1, 0, 1, True]], end, 1, 0, False, passed, [])


def test_fresh_binding():
    data = sample()
    data["FV08"]["sol"]["notes_ms"].pop()
    with pytest.raises(ValueError):
        d.current(data)
    data = sample()
    data["FV08"]["sol"]["calls"][-1][-1] = True
    with pytest.raises(ValueError):
        d.current(data)


def test_observed():
    a = d.audit(sample())
    assert [a["full"][str(t)] for t in d.CHECKS] == [[59, 31], [20, 16], [0, 0]]
    archived = a["archive"]["by_second"]
    assert a["archive"]["tail_max_ms"] == 516260
    assert all(s["tool"] == [0, 0] for s in archived.values())
    assert archived["480"]["timer"] == [11, 9]
    assert archived["480"]["no_tool_pass"] == [8, 7]
    assert archived["481"]["timer"] == [10, 8]
    fresh = a["fresh"]["by_second"]
    assert fresh["360"]["tool"] == [1, 1]
    assert all(s["successful"] == [0, 0] for s in fresh.values())
    for t in ("599", "600", "601"):
        assert fresh[t] == {
            "timer": [2, 2],
            "tool": [0, 0],
            "successful": [0, 0],
            "no_tool_pass": [1, 1],
            "no_tool_submit": [1, 1],
        }
    assert a["notes_by_600"] == {
        "FV01_sol": 3,
        "FV01_astra": 5,
        "FV08_sol": 3,
        "FV08_astra": 4,
    }
    z = d.current(sample())["FV08", "sol"]
    assert (z["last"], z["ok"], z["tail"]) == (445960, 226398, 274040)
