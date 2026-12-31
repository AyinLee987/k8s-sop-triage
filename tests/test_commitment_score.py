import json
from copy import deepcopy

import pytest

from scripts.commitment_score import score


def _row(case, arm, first, service, prior="hold", *, word=False, d=True, both=True):
    return {
        "case": case,
        "arm": arm,
        "first": first,
        "service": service,
        "prior": prior,
        "word": word,
        "D": d,
        "L": both,
    }


def _sample():
    rows = {
        "a": _row("q001", "A1", "x", "y"),
        "b": _row("q002", "A1", "x", "y", both=False),
        "c": _row("q003", "A1", "x", "x", "send", word=True),
        "d": _row("q004", "A1", "x", "x", "send", d=False, both=False),
        "e": _row("u001", "TL", "third", "x"),
        "f": _row("u002", "TL", "x", "y", d=False, both=False),
        "g": _row("u003", "TL", "x", "x", "send"),
        "h": _row("t002", "TT", "x", "z"),
    }
    labels = {
        "q001": "x",
        "q002": "y",
        "q003": "y",
        "q004": "x",
        "u001": "z",
        "u002": "y",
        "u003": "x",
        "t002": "x",
        "t012": "other",
    }
    return rows, labels


def test_per_version_expectations_and_development_exclusion():
    rows, labels = _sample()
    saved = deepcopy((rows, labels))
    out = score(rows, labels)
    assert (rows, labels) == saved
    assert json.loads(json.dumps(out)) == out
    q, u, ob, t = (out["groups"][k] for k in ("q", "u", "ob", "t"))
    assert (q["send"], u["send"], ob["send"], t["send"]) == (4, 3, 7, 1)
    assert (ob["cases"], ob["wrong"], ob["new_wrong"]) == (7, 3, 2)
    assert t["methods"]["BL"]["new_wrong_cases"] == ["t002"]
    assert ob["by_arm"]["A1"]["B"] == {"send": 2, "new_wrong": 1, "wrong": 1}
    assert ob["by_arm"]["TL"]["budget"]["BL"] == 1
    methods = ob["methods"]
    main = methods["BL"]
    assert main["new_wrong_cases"] == ["q001", "u001"]
    assert main["hold_right_to_wrong"] == main["hold_wrong_to_wrong"] == 1
    assert main["expected"] == {"caught": 5 / 6, "new_wrong": 7 / 12}
    assert main["expected_B"] == {"caught": 1, "new_wrong": 1}
    assert methods["BD"]["expected_B"]["new_wrong"] == 1.5
    assert methods["word"]["send_wrong_to_wrong"] == 1
    assert methods["word"]["new_wrong"] == 0
    assert methods["none"]["alerts"] == 0
    assert methods["B"]["recovered"] == 2
    assert methods["L"]["blocked_cases"] == ["u003"]
    assert methods["D"]["alerts"] == 5
    assert out["advance"] and out["services"] == ["x", "z"]


def test_do_not_transfer_a_hit_across_answers_to_one_ticket():
    rows = {
        "i": _row("q001", "A1", "x", "x", "send"),
        "ii": _row("q001", "A2", "y", "x"),
        "iii": _row("q001", "B1", "y", "z"),
        "iv": _row("q001", "B2", "y", "z"),
    }
    out = score(rows, {"q001": "y"})
    ob = out["groups"]["ob"]
    assert ob["cases"] == 1 and ob["send"] == 4
    assert ob["methods"]["BL"]["caught"] == 3
    assert not out["gate"]["two_cases"] and not out["advance"]
    rows["ii"]["service"] = "y"
    rows["ii"]["first"] = "x"
    ob = score(rows, {"q001": "y"})["groups"]["ob"]
    assert ob["methods"]["BL"]["recovered_cases"] == ["q001"]
    assert ob["methods"]["BL"]["caught_cases"] == ["q001"]
    assert ob["methods"]["BL"]["caught"] == 2
    assert ob["methods"]["BL"]["blocked"] == 1
    assert ob["methods"]["change"]["alerts"] == 3


def test_random_tie_does_not_advance_and_uses_only_new_misdispatches():
    rows, labels = _sample()
    for i in ("b", "f"):
        rows[i]["prior"] = "send"
    rows["c"]["service"] = "z"
    rows["c"]["first"] = "y"
    out = score(rows, labels)
    methods = out["groups"]["ob"]["methods"]
    assert methods["L"]["send_right_to_wrong"] == 1
    assert methods["BL"]["expected_B"]["new_wrong"] == 2
    assert out["gate"]["above_random"]
    assert not out["gate"]["above_B_random"] and not out["advance"]


def test_only_distinct_external_services_count_and_blocking_ties_stop():
    rows, labels = _sample()
    labels["u001"] = "x"
    rows["e"]["service"] = "z"
    out = score(rows, labels)
    assert out["gate"]["two_cases"] and not out["gate"]["two_services"]
    assert not out["advance"]
    rows, labels = _sample()
    rows["b"]["L"] = True
    rows["f"].update(D=True, L=True)
    out = score(rows, labels)
    assert not out["gate"]["above_blocked"] and not out["advance"]


def test_empty_versions_and_ineligible_rows():
    out = score({}, {"q001": "x"})
    assert out["groups"]["ob"]["methods"]["BL"]["expected_B"]["new_wrong"] == 0
    assert not out["advance"]
    rows, labels = _sample()
    with pytest.raises(ValueError):
        score({**rows, "duplicate": rows["a"]}, labels)
    with pytest.raises(ValueError):
        score(rows, {})
    rows["a"]["arm"] = "TT"
    with pytest.raises(ValueError):
        score(rows, labels)
