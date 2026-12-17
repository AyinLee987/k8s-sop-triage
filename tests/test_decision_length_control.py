"""Length-only controls must retain ties and fix the review count within each question."""

from itertools import combinations, product

import pytest
from test_decision_coverage import _screen

from scripts import decision_length_control as lab


def _rows(*questions):
    screens, labels = {}, {}
    for index, question in enumerate(questions, 1):
        for repeat, (length, selected, passed) in enumerate(question, 1):
            name = f"FL{index:02d}-r{repeat}.json"
            row = _screen(1, 1) if selected else _screen(None, 0)
            screens[name] = {**row, "turns": length}
            labels[name] = {"passed": passed}
    return screens, labels


def _check(*questions):
    screens, labels = _rows(*questions)
    report = lab.summarize(screens, labels)
    assert "FL0" not in repr(report) + lab.render(report)
    assert report == lab.summarize(dict(reversed(screens.items())), labels)
    first = report["profiles"]["answer_preview"]
    assert all(row == first for row in report["profiles"].values())
    return first


@pytest.mark.parametrize("selected", list(product((False, True), repeat=3)))
@pytest.mark.parametrize("lengths", [(5, 5, 5), (1, 5, 5), (3, 3, 1), (1, 4, 9)])
def test_exact_ties_are_counted_and_never_broken_by_grades(selected, lengths):
    # Only the third run failed. Compare to direct enumeration by integer indices.
    question = [(lengths[i], selected[i], i != 2) for i in range(3)]
    row = _check(question)
    n = sum(selected)
    options = list(combinations(range(3), n))
    durations = [sum(lengths[i] for i in option) for option in options]
    longest = [option for option, t in zip(options, durations, strict=True) if t == max(durations)]
    cost = sum(lengths[i] for i in range(3) if selected[i])
    assert row["plans"] == len(options)
    assert row["selected"] == n and row["turns"] == cost
    high = row["longest"]
    assert high["plans"] == len(longest)
    assert high["turns"] == sum(sorted(lengths, reverse=True)[:n])
    assert high["min_failed"] == int(all(2 in item for item in longest))
    assert high["max_failed"] == int(any(2 in item for item in longest))
    for metric, included in (
        ("shared_runs", selected),
        ("shared_failed", [False, False, selected[2]]),
    ):
        overlap = [sum(included[i] for i in item) for item in longest]
        assert high[metric] == [min(overlap), max(overlap)]
    assert row["within_turns"] == {
        "plans": sum(t <= cost for t in durations),
        "at_least": sum(
            t <= cost and (not selected[2] or 2 in item) for item, t in zip(options, durations, strict=True)
        ),
        "strictly_shorter_at_least": sum(
            t < cost and (not selected[2] or 2 in item) for item, t in zip(options, durations, strict=True)
        ),
    }


def test_total_length_cap_can_trade_turns_between_questions_but_not_review_slots():
    row = _check(
        [(3, True, False), (1, False, True), (2, False, False)],
        [(1, True, True), (2, False, False), (3, False, True)],
        [(12, False, False), (12, False, False), (12, False, False)],
    )
    assert row["plans"] == 9 and row["turns"] == 4
    assert row["longest"]["turns"] == 6 and row["longest"]["plans"] == 1
    assert row["within_turns"] == {"plans": 6, "at_least": 4, "strictly_shorter_at_least": 2}


def test_tied_questions_allow_all_6561_plans_without_named_labels():
    row = _check(*([[(3, True, False), (3, False, True), (3, False, True)]] * 8))
    assert row["plans"] == row["longest"]["plans"] == row["within_turns"]["plans"] == 3**8
    assert row["longest"]["shared_runs"] == [0, 8]
    assert row["within_turns"]["at_least"] == 1


def test_invalid_original_costs_do_not_get_substituted(monkeypatch, capsys):
    screens, labels = _rows([(3, True, False), (3, False, True), (1, False, True)])
    next(iter(screens.values()))["turns"] = True
    monkeypatch.setattr(lab.dispatch_coverage, "_checked", lambda _: (screens, labels, {}))
    with pytest.raises(SystemExit) as stop:
        lab.main([])
    result = capsys.readouterr()
    assert stop.value.code == 2 and not result.out and "FL" not in result.err
