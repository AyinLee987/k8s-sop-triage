"""First lower-bound divergence and the choices still available at that point."""

from types import SimpleNamespace
from unittest.mock import Mock

import monitor_first_gap as private
import pytest

from scripts import monitor_first_gap as score


def test_trace_excludes_future_work_and_stops_on_one_changed_bound(monkeypatch):
    def batches():
        yield 2, "early"
        yield 3, "now"
        pytest.fail("read past the first divergence")

    plans = {
        1: (SimpleNamespace(visible_from=2), "short", 50),
        2: (SimpleNamespace(visible_from=3), "uncompressed", 0),
        3: (SimpleNamespace(visible_from=3), "ignored", 30),
        4: (SimpleNamespace(visible_from=4), "future", 60),
    }
    # At 2 only the verified count differs. At 3 the maximum still matches.
    rows = [[2, 7, 2, 3, 12, 2, 3], [3, 9, 2, 4, 16, 3, 4]]
    visible = {i: plans[i] for i in (1, 2, 3)}
    case = {"states": [[9, 2, 4], [16, 3, 4]]}
    observe = Mock(side_effect=rows)
    grid = Mock(return_value=case)
    verify = Mock()
    monkeypatch.setattr(private, "observe", observe)
    monkeypatch.setattr(private.matrix, "grid", grid)
    monkeypatch.setattr(private, "verify", verify)
    result = private.trace(batches(), plans, {3, 4})
    assert result == {"observations": rows, "gap": case}
    assert observe.call_args_list[0].args == (2, "early", {1: plans[1]}, set())
    assert observe.call_args_list[1].args == (3, "now", visible, {3})
    grid.assert_called_once_with("now", visible, outside={3})
    verify.assert_called_once_with("now", visible, {3}, case)


def test_verified_count_alone_never_requests_a_grid(monkeypatch):
    rows = [[2, 4, 0, 0, 12, 0, 0], [3, 5, 0, 2, 13, 0, 2]]
    monkeypatch.setattr(private, "observe", Mock(side_effect=rows))
    grid = Mock()
    monkeypatch.setattr(private.matrix, "grid", grid)
    assert private.trace([(2, []), (3, [])], {}, set()) == {
        "observations": rows,
        "gap": None,
    }
    grid.assert_not_called()


def sample():
    # Page 22 is a subset of 11. The smaller page 33 contributes two new records.
    return {
        "pages": [
            [11, 2, 10, 12, 4, 3, 1, 0, 3],
            [22, 3, 8, 10, 3, 2, 0, 0, 2],
            [33, 3, 5, 7, 2, 1, 0, 0, 1],
        ],
        "states": [
            [0, 0, 0],
            [6, 1, 2],
            [5, 1, 2],
            [6, 1, 2],
            [2, 0, 0],
            [8, 2, 2],
            [7, 1, 2],
            [8, 2, 2],
        ],
    }


def test_sensitivity_needs_two_distinct_unread_pages_with_opposite_outcomes():
    case = sample()
    assert score.sensitive(case) == [11, 33]
    # If both remaining pages succeed, a repeated page or stop must not count.
    case["states"][3] = [7, 2, 2]
    case["states"][6] = [6, 1, 2]
    assert score.sensitive(case) == [22, 33]
    two = {"pages": case["pages"][:2], "states": case["states"][:4]}
    assert score.sensitive(two) == []


def test_greedy_recomputes_marginal_counts_and_stops_on_both_bounds():
    case = sample()
    assert score.choose(case, "orders") == 3
    assert score.choose(case, "new") == score.choose(case, "best") == 5
    case["states"][1] = case["states"][3] = [6, 2, 2]
    assert score.sensitive(case) == [22, 33]
    for strategy in ("new", "orders", "best"):
        assert score.choose(case, strategy) == 1


def test_archive_rejects_a_future_page_even_with_a_matching_digest(monkeypatch):
    data = score.archive()
    item = data["FL03-r2"]
    item["gap"]["pages"][0][1] = item["observations"][-1][0] + 1
    original = score.h.get
    monkeypatch.setattr(
        score.h, "get", lambda f: data if f == score.DOC else original(f)
    )
    monkeypatch.setattr(score, "DIGEST", score.h.digest(data))
    with pytest.raises(ValueError):
        score.archive()


def test_frozen_prefixes_and_all_assigned_cases():
    data = score.archive()
    assert len(data) == 42
    assert score.summarize(data) == {
        "counts": {
            "batches": 587,
            "no_gap": 25,
            "triggered": 17,
            "silent_alert": 11,
            "sensitive": 5,
            "pages_1": 2,
            "pages_2": 9,
            "pages_3": 5,
            "pages_5": 1,
        },
        "selection": {
            "orders": {"pages": 20, "cost": 150365, "exact": 15, "alert_returned": 9},
            "new": {"pages": 25, "cost": 191359, "exact": 14, "alert_returned": 9},
            "best": {"pages": 18, "cost": 122249, "exact": 16, "alert_returned": 10},
        },
    }
    phase, cases = score.cohort()
    assert phase == "first"
    assert {k: score.sensitive(c) for k, c in cases.items()} == {
        "FL03-r2": [15, 30],
        "FL03-r3": [],
        "FL01-r2": [5, 11],
        "FL08-r2": [5, 18],
        "FV07-r3": [9, 18],
        "FV08-r1": [11, 15],
    }
    assert all(c == data[k]["gap"] for k, c in cases.items())


def test_known_fv07_cannot_be_the_third_reason_to_use_early_prefixes(monkeypatch):
    monkeypatch.setattr(
        score, "archive", lambda: {k: {"gap": sample()} for k in ("a", "b", "FV07-r3")}
    )
    monkeypatch.setattr(score.trial, "archive", lambda: {"late": sample()})
    monkeypatch.setattr(score.a.transfer, "archive", dict)
    assert score.cohort() == ("last", {"late": sample()})
