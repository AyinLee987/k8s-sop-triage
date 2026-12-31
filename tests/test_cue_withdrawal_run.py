import pytest

from scripts import cue_withdrawal_replay as r


def data(which):
    task = r.t.verified()["tasks"][which]
    m = (
        {"action": "hide_start"}
        if which == "audit"
        else {"pick": "unknown", "wrong": "both", "approve": "no"}
    )
    rows = {
        j: {
            "marks": {**m, "sha": "1" * 64},
            "issue": "",
            "usage": [30, 2, 11],
            "time": 3.25,
        }
        for j in task["jobs"]
    }
    return {"input": r.t.DIGEST, "part": {**task, "records": rows}}


def test_audit():
    obj = data("audit")
    key, arm = obj["part"]["jobs"]["003"]
    obj["part"]["records"]["003"].update(marks=None, issue="exit", usage=None)
    acts, cost = r.audit.decode(obj)
    assert cost["valid"] == 23 and acts[key][arm] is None
    assert cost["tokens"] == [690, 46, 253]


def test_replay():
    obj = {"replay": data("replay"), "audit": r.audit.DIGEST}
    replies, cost = r.decode(obj)
    assert cost["valid"] == 160
    assert len(replies["q026"]) == 24 and len(replies["q050"]) == 8


def test_no_unknown_choices_or_replaced_inputs():
    obj = data("audit")
    obj["part"]["records"]["001"]["marks"]["action"] = "dispatch"
    with pytest.raises(ValueError):
        r.audit.decode(obj)
    with pytest.raises(ValueError):
        r.decode({"replay": data("replay"), "audit": "unverified"})
    with pytest.raises(ValueError):
        r.audit.decode(data("replay"))
