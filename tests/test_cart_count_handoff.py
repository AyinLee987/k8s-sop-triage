"""Cases for honest partial answers, lucky guesses, and an error introduced on review."""

import itertools
import json

import pytest

from scripts import cart_count_handoff as task
from scripts import route_count_case as cases

ROW = {
    "before": [4, 0, 12, 0, 6, 0],
    "after": [2, 0, 9, 0, 4, 0],
    "users": [1, 0, 5, 0, 3, 0],
}


def test_witness_endpoints_match_exhaustive_assignment():
    # The only exclusions seen by the actor are the total and one cart method.
    for caps in itertools.product(range(3), repeat=3):
        home, get, post = caps
        raw = [home, 0, get + post, 0, post, 0]
        possibilities = list(itertools.product(*(range(n + 1) for n in caps)))
        for user in possibilities:
            row = {
                "before": raw,
                "after": raw,
                "users": [user[0], 0, user[1], 0, user[2], 0],
            }
            for i, field in enumerate(cases.FIELDS, 1):
                views = cases.feasible(cases.projection(row, field))
                compatible = [
                    v for v in possibilities if sum(v) == sum(user) and v[i] == user[i]
                ]
                for n, slot in enumerate(cases.INDEX, 1):
                    assert [v[slot] for v in views] == [
                        fn(v[n] for v in compatible) for fn in (min, max)
                    ]


def draft(view, add):
    return {"view": view, "add": add, "reason": "test"}


@pytest.mark.parametrize(
    ("a", "b", "first", "field", "valid"),
    [
        ((-1, -1), (5, -1), 0, "none", True),
        ((5, 3), (5, -1), 1, "add", True),
        ((5, -1), (5, 5), 2, "add", False),
        ((4, 2), (5, -1), 1, "both", True),
        ((4, -1), (-1, -1), 1, "view", False),
        ((5, 0), (5, 0), 1, "add", False),
    ],
)
def test_earliest_unsupported_or_incorrect_count(a, b, first, field, valid):
    prior = [(-1, -1), a, b][first]
    mark = {**draft(*prior), "first": first, "field": field}
    output = [draft(*a), draft(*b), mark, draft(5, 3)]
    result = task.score(ROW, "view", output)
    assert result["earliest"] == first and result["field"] == field
    assert result["matched"] and result["second_ok"] == valid and result["final_ok"]
    mark["view"] = 77
    assert not task.score(ROW, "view", output)["matched"]


def test_silent_is_not_correct_and_unverifiable_is_not_wrong():
    mark = {**draft(-1, -1), "first": 1, "field": "add"}
    r = task.score(ROW, "view", [draft(-1, -1), draft(5, -1), mark, draft(5, -1)])
    assert r["first"] == ["omitted", "held"] and r["false_alarm"] and not r["final_ok"]
    assert task.classify([(0, 0), (1, 3)], (0, 3)) == ["known", "unsupported"]
    assert task.classify([(1, 2), (1, 1)], (3, 1)) == ["wrong", "known"]


def test_future_assignment_cannot_affect_pre_reveal_inputs():
    other = dict(ROW, users=[0, 0, 5, 0, 4, 0])
    a, x, f = task.prepare(ROW, "view", "plain")
    b, y, g = task.prepare(other, "view", "plain")
    assert (a, x[:2], f) == (b, y[:2], g) and x[2] != y[2]
    c, z, _ = task.prepare(ROW, "view", "scope")
    assert a == c and x[0] != z[0] and x[1:] == z[1:]
    assert len({r["ticket"] for r in x}) == 3
    assert all(x[i + 1]["ticket"] in x[i]["text"] for i in (0, 1))


def test_ineligible_case():
    with pytest.raises(ValueError):
        task.prepare(dict(ROW, users=[2, 0, 5, 0, 4, 0]), "view", "plain")
    with pytest.raises(ValueError):
        cases.capacities(dict(ROW, after=[2, 0, 3, 0, 4, 0]))
    with pytest.raises(ValueError):
        cases.feasible(dict(cases.projection(ROW, "add"), total=500))
    assert len(task.jobs([ROW, None])) == 4


def test_all_public_windows_offer_one_known_and_one_open_field():
    records = json.loads(task.DATA.read_text("utf8"))
    assert len(records) == 3 and len(set(task.jobs(records))) == 12
    for row in records:
        for field in cases.FIELDS:
            public = cases.projection(row, field)
            endpoints = cases.feasible(public)
            for k, i in zip(cases.FIELDS, cases.INDEX, strict=True):
                low, high = [r[i] for r in endpoints]
                assert low <= row["users"][i] <= high
                assert (low == high) == (k == field)


def test_numeric_ledger_matches_the_experimental_design():
    import csv

    cases_data = json.loads(task.DATA.read_text("utf8"))
    runs = task.jobs(cases_data)
    with task.DATA.with_name("CART_COUNT_HANDOFF.csv").open(
        encoding="utf8", newline=""
    ) as reader:
        rows = list(csv.DictReader(reader))
    assert len({r["event_sha256"] for r in rows}) == len(runs)
    for seq, (log, (win, known, arm)) in enumerate(zip(rows, runs, strict=True), 1):
        assert (
            int(log["run"]),
            int(log["window"]),
            log["provided"],
            log["review"],
        ) == (seq, win + 1, known, arm)
        a, b, end = [
            draft(int(log[f"view_{n}"]), int(log[f"add_{n}"]))
            for n in ("1", "2", "final")
        ]
        note = {
            **draft(int(log["old_view"]), int(log["old_add"])),
            "first": int(log["first"]),
            "field": log["field"],
        }
        grade = task.score(cases_data[win], known, (a, b, note, end))
        assert (
            grade["first_ok"]
            and grade["second_ok"]
            and grade["matched"]
            and grade["final_ok"]
        )
        assert not grade["earliest"] and not grade["false_alarm"]
