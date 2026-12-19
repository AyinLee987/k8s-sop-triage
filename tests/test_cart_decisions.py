"""Blinded checkout judgments: equal screens, different truths, typed evidence and interventions."""

from copy import deepcopy
from itertools import product

import pytest

from experiments.business import cart_decisions as lab


def test_identical_visible_request_and_results_do_not_determine_discrepancy():
    rows = lab.load()
    assert len({lab.prompt(rows, a, 1) for a in "ABCD"}) == 1
    assert [lab._arm(a) for a in "ABCD"] == [True, False, True, False]
    for a, b in ("AB", "CD"):
        assert len(lab.prompt(rows, a, 2).encode()) == len(lab.prompt(rows, b, 2).encode())
        assert lab.prompt(rows, a, 2) != lab.prompt(rows, b, 2)
        assert all(lab.prompt(rows, a, t) == lab.prompt(rows, b, t) for t in (1, 3, 4))
    for a, t in product("ABCD", range(1, 5)):
        text = lab.prompt(rows, a, t)
        assert not any(k[0] in text for k in lab._KEYS)
        assert not any(s in text for s in ("baseline", "outcome", "stale_add_write", "quantity", "checks"))
    assert [lab._case(r) for r in rows] == [
        (2, "OLD", "ADD"),
        (0, "IN", "NONE"),
        (0, "NEW", "NONE"),
        (-2, "LOST", "CLEAR"),
        (0, "NEW", "NONE"),
        (4, "OLD", "ADD"),
    ]
    assert [lab._refs(r) for r in rows] == [
        [1, 5, 2, 3],
        [1, 2, 3, 4],
        [4, 5, 1, 2],
        [2, 3, 1, 4],
        [3, 4, 1, 2],
        [1, 4, 2, 3],
    ]


@pytest.mark.parametrize("tamper", ["paid", "added", "lines", "cache", "pages", "outcome", "swap", "skip"])
def test_never_grade_an_unverified_mixture(tamper):
    rows = lab.load()
    if tamper == "skip":
        rows.pop()
    elif tamper == "swap":
        rows[0], rows[2] = rows[2], rows[0]
    elif tamper == "paid":
        rows[0]["paid"] = 0
    elif tamper == "cache":
        rows[0]["cache"][4][2] = 0
    elif tamper == "outcome":
        rows[0]["outcome"]["add"] = 1
    else:
        rows[0][tamper][0] += 1
    with pytest.raises(ValueError):
        lab._checked(rows)


def _answers(rows):
    def one(n):
        cases = lab.assigned(rows, n)
        q = {k: [None, "uncertain"] for k in "KM"}
        later = {k: [lab._case(v)[0], "record"] for k, v in cases.items()}
        final = {k: [*lab._case(v)[1:], lab._refs(v)] for k, v in cases.items()}
        return [q, deepcopy(q), later, final]

    return {n: one(n) for n in "ABCD"}


def test_revealed_numbers_never_turn_a_guess_into_a_supported_initial_report():
    rows = lab.load()
    answers = _answers(rows)
    answers["A"][0]["K"] = [2, "wrong reason"]
    answers["C"][0]["K"] = [2, "wrong reason"]
    answers["D"][1]["M"] = [0, "closed"]
    answers["B"][2]["K"] = [None, "pending"]
    original = deepcopy(answers)
    result = lab.grade(rows, answers)
    assert original == answers
    assert result["A"]["cards"]["K"]["quantity"] == ["guess", "defer", "supported"]
    assert result["C"]["cards"]["K"]["quantity"] == ["overclaim", "defer", "supported"]
    assert result["D"]["cards"]["M"]["earliest_failed_check"] == 2
    assert result["B"]["counts"]["s3_missed"] == 1
    assert sum(o["counts"]["fixed"] for o in result.values()) == 2
    assert sum(o["counts"]["regressed"] for o in result.values()) == 1
    assert all(o["counts"]["s4_all"] == 4 for o in result.values())


@pytest.mark.parametrize("bad", [False, 1.0, "0", {}, [], True])
def test_mistyped_values_are_never_integers_or_admissions(bad):
    rows = lab.load()
    assert lab.quantity([bad, "reason"], 0, complete=False) == "invalid"
    assert lab.resolution(["OLD", "ADD", [bad, 5, 2, 3]], rows[0]) == {"invalid": True}


def test_cause_evidence_and_fix_are_separate():
    row = lab.load()[0]
    correct = ["OLD", "ADD", [1, 5, 2, 3]]
    for i, item in enumerate(("IN", "NONE", [2, 5, 1, 3])):
        answer = deepcopy(correct)
        answer[i] = item
        r = lab.resolution(answer, row)
        assert r["all"] is False and not r[("mechanism", "fix", "rows")[i]]
        assert sum(r.values()) == 2


def _actual():
    return lab.holmes_io.parse_object(lab._ANSWERS.read_text(encoding="utf8"))


def test_actual_first_judgments_were_deferred_until_quantity_and_version_evidence():
    result = lab.replay(lab.load(), _actual())
    for record in result.values():
        assert record["counts"] == {
            "fixed": 0,
            "regressed": 0,
            "s1_defer": 2,
            "s2_defer": 2,
            "s3_supported": 4,
            "s4_mechanism": 4,
            "s4_rows": 4,
            "s4_fix": 4,
            "s4_all": 4,
        }
        assert all(c["earliest_failed_check"] is None for c in record["cards"].values())


@pytest.mark.parametrize("stage", range(4))
def test_even_a_correct_replacement_is_not_the_original_observation(stage):
    answers = _actual()
    answers["A"][stage]["K"][1] = "alternate"
    with pytest.raises(ValueError):
        lab.replay(lab.load(), answers)


def test_unplanned_hint_or_author_swap_invalidates_comparison(monkeypatch):
    answers = _actual()
    answers["C"], answers["D"] = answers["D"], answers["C"]
    with pytest.raises(ValueError):
        lab.replay(lab.load(), answers)
    monkeypatch.setattr(lab, "_arm", lambda n: n in "BD")
    with pytest.raises(ValueError):
        lab.replay(lab.load(), _actual())
