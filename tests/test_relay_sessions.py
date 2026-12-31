import json

import pytest

from scripts import relay_sessions as r


def test_exclude_later_rows_and_keep_inputs_identical_except_note():
    data = {"工单": "ticket", "early": ["old"], "full": ["old", "new"]}
    assert "new" not in r.prompt(data, "early", None)
    left, right = (
        json.loads(r.prompt(data, "full", None).split("\n")[-1]),
        json.loads(r.prompt(data, "full", ["frontend"]).split("\n")[-1]),
    )
    assert left.pop("接班记录") is None
    assert right.pop("接班记录") == ["frontend"]
    assert left == right
    with pytest.raises(ValueError):
        r.prompt(data, "early", ["frontend"])
    with pytest.raises(ValueError):
        r.prompt({**data, "工单": "FV09-r2"}, "full", None)


def test_reject_bad_names_and_references():
    a = {"service": "cartservice", "ref": 1}
    for items in [
        [a, a],
        [{**a, "ref": True}],
        [{**a, "ref": 4}],
        [{**a, "service": "bogus"}],
    ]:
        with pytest.raises(ValueError):
            r.mark({"suspects": items}, [1, 2])
    assert r.mark({"suspects": []}, [1, 2])["refs"] == {}
    assert r.mark({"suspects": [a]}, [1, 2])["refs"] == {"cartservice": 1}


def test_scheduled_six_independent_handoffs():
    plan = r.verified()
    meta = plan["pages"]
    assert len(meta) == 42 and len(plan["first"]) == 42 and len(plan["last"]) == 252
    assert all(8 == p["cut"] < p["stop"] for p in meta.values())
    initial = {key: ["frontend"] for key in meta}
    notes, sham = r.assignments(plan, initial)
    for j, (k, a) in plan["last"].items():
        if a[0] == "A":
            assert notes[j] is None
        elif a[0] == "B":
            assert notes[j] == ["frontend"]
        else:
            assert notes[j] == sham[k] and len(notes[j]) == 1


def test_wrong_public_citation_does_not_match_prefix():
    note = r.mark({"suspects": [{"service": "checkoutservice", "ref": 8}]}, [8])
    job = {"001": ["k", "P"]}
    part = {
        "jobs": job,
        "seal": {},
        "records": {"001": {"issue": "", "usage": None, "marks": note}},
    }
    block = {"part": part, "seconds": {"001": 8}}
    for n in [7, 8]:
        meta = {"k": {"early": {"usable": [n]}}}
        if n == 8:
            assert r.values(block, job, {}, meta, "early") == {
                "k": {"P": ["checkoutservice"]}
            }
        else:
            with pytest.raises(ValueError):
                r.values(block, job, {}, meta, "early")
