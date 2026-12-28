import pytest

from scripts import review_form_trial as trial


def batch(decisions):
    return [
        {
            "case": case,
            "rep": rep,
            "arm": arm,
            "valid": True,
            "move": decisions[arm][rep - 1],
        }
        for stage, case, rep, arm in trial.schedule()
        if stage == "pilot"
    ]


def test_expansion_only_on_valid_stable_neighbors():
    rows = batch({"base": "000", "Q": "010", "S": "110", "QS": "111"})
    assert not trial.expand(rows)
    full = batch({"base": "000", "Q": "111", "S": "110", "QS": "111"})
    assert trial.expand(full)
    full[-1]["valid"] = False
    assert not trial.expand(full)
    with pytest.raises(ValueError):
        trial.expand(full[:-1])


def test_only_declared_fields_change():
    assert len(list(trial.schedule())) == 60
    for arm in trial.ARMS:
        _, shape = trial.design(arm)
        names = shape["required"]
        assert names[:3] == ["move", "issued", "reason"]
        assert ("quote" in names) == ("Q" in arm)
        assert ("uncertainty" in names) == ("S" in arm)


@pytest.mark.parametrize("arm", trial.ARMS)
def test_invalid_citation_cannot_be_counted_as_preservation(arm):
    material = {
        "archive": {"report": {"root_causes": [{}]}},
        "receipts": [
            {"issued": 32, "text": "abcdefghij"},
            {"issued": 33, "text": "ijklmnop"},
        ],
    }
    reply = {"move": 0, "issued": 32, "reason": "fact\ndoubt"}
    if "S" in arm:
        reply.update(reason="fact", uncertainty="doubt")
    if "Q" in arm:
        reply["quote"] = "ijklmnop"
        bad = trial.assess(reply, arm, material)
        assert bad["move"] == 0 and not bad["valid"] and not bad["citation"]
        reply["quote"] = "abcdefgh"
    assert trial.assess(reply, arm, material)["valid"]
    reply["reason"] = "x" * 101 + "\nwhy"
    assert not trial.assess(reply, arm, material)["valid"]


def test_no_runs_from_absent_freeze(monkeypatch, tmp_path):
    monkeypatch.setattr(trial, "material", lambda *_: {})
    monkeypatch.setattr(
        trial, "call", lambda *a, **kw: pytest.fail("unexpected session")
    )
    with pytest.raises(ValueError):
        trial.run(tmp_path, tmp_path / "missing", "run")
