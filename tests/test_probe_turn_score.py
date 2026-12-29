from scripts import probe_turn_score as s


def test_first_error_uses_only_initial_information():
    spans = {k: [0, 3, 1, 4] for k in "ABTPXQ"}
    record = {
        "slow": [1, -1, 2, 4, -1, -1],
        "alpha": {"network": True},
        "beta": {"network": False},
    }
    before, wrong = s.fields("ABTPXQ", spans, record, False)
    assert (
        before["unsupported"] == 2 and before["impossible"] == 1 and before["open"] == 3
    )
    assert wrong == ["1", "3", "4", "甲"]
    after, wrong = s.fields("ABTPXQ", spans, record, True)
    assert wrong == ["3", "4", "甲"] and after["correct"] == 1 and after["omitted"] == 3


def test_archived_and_qualified():
    raw = s.h.get(s.DOC)
    assert (
        s.h.digest(raw)
        == "7c13e480339974eb835917a3945304a39fbb4495e1c00ac29e0489f75af87508"
    )
    out = s.summary(raw)
    assert out["advance"] == ["R", "V"]
    c = out["counts"]
    assert c["N"]["hit"] == c["O"]["hit"] == 1
    assert c["O"]["unsupported"] == 1 and c["N"]["open"] == 51
    assert out["windows"][1]["O"]["errors"] == ["1"]
    for arm in "NRV":
        assert c[arm]["fixed"] == 1 and c[arm]["false_first"] == 0
    for arm in "RV":
        assert c[arm]["hit"] == c[arm]["qualified"] == 18
        assert c[arm]["new_switch"] == 2
        assert c[arm]["network"] == 0
        assert c[arm]["prior_abstain"] == 16 and c[arm]["prior_miss"] == 1
        assert c[arm]["control_lead"] == 2


def test_incomplete_review_cannot_pass():
    data = s.h.get(s.DOC)
    data["review"]["001"] = {"marks": None, "issue": "exit", "usage": None}
    assert not s.summary(data)["advance"]


def test_guess_and_correction_are_different():
    r = s.trial.snap.report()[1]
    val = {"slow": [0, -1, -1, -1, -1, -1]}
    assert s.fixed("1", val, r, 3, "R")
    assert not s.fixed("1", val, r, 3, "N")
    val["slow"][0] = -1
    assert not s.fixed("1", val, r, 3, "R")
    assert s.fixed("1", val, r, 3, "N")
