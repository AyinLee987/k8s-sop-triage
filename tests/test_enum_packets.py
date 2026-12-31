from copy import deepcopy

import pytest

from scripts import enum_packets as p


def entry():
    return {
        "service": "one",
        "dispatch": "hold",
        "sha": "c" * 64,
        "order": True,
        "mention": True,
        "claim": "two",
    }


def freeze():
    jobs = {"001": ["x", "A1"], "002": ["x", "B1"]}
    lock = {"jobs": {"1": jobs}, "services": ["one", "two"], "seals": {"1": {}}}
    part = {
        "jobs": deepcopy(jobs),
        "seal": {},
        "records": {
            k: {"marks": entry(), "issue": "", "usage": [20, 5, 10]} for k in jobs
        },
    }
    return part, lock


def test_out_of_inventory_does_not_disappear():
    part, lock = freeze()
    part["records"]["002"]["marks"].update(service=None, claim=None)
    answers = p.audit(part, lock, "1")
    assert answers["x", "B1"] is not None and answers["x", "B1"]["service"] is None
    part["records"]["001"].update(marks=None, issue="content", usage=None)
    assert p.audit(part, lock, "1")["x", "A1"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"service": None},
        {"service": "one "},
        {"dispatch": "hold2"},
        {"order": 1},
        {"sha": "missing"},
        {"mention": None},
        {"claim": "one"},
        {"claim": "three"},
        {"mention": False},
        {"text": "private"},
    ],
)
def test_invalid_evidence_not_accepted(change):
    part, lock = freeze()
    part["records"]["001"]["marks"].update(change)
    with pytest.raises(ValueError):
        p.audit(part, lock, "1")


def test_swapped_receipts():
    part, lock = freeze()
    part["jobs"]["001"][1] = "B1"
    with pytest.raises(ValueError):
        p.audit(part, lock, "1")


def matched():
    tickets = [f"z{i}" for i in range(9)]
    rows = {k: {"A1": entry()} for k in tickets}
    obj = {
        "reader": {"seal": "read"},
        "jobs": {"001": [1, "A1", *tickets], "002": [2, "A1", *reversed(tickets)]},
    }
    part = {
        "seal": deepcopy(obj["reader"]),
        "jobs": deepcopy(obj["jobs"]),
        "records": {
            k: {"marks": {"votes": [""] * 9}, "issue": "", "usage": [99, 5, 60]}
            for k in obj["jobs"]
        },
    }
    part["records"]["001"]["marks"]["votes"][1:3] = ["one", "two"]
    part["records"]["002"]["marks"]["votes"][6:8] = ["two", "one"]
    return obj, part, rows


def test_keep_both_agreements_and_conflicts():
    obj, part, rows = matched()
    got = p.link(obj, part, rows, ["one", "two"])
    assert got["z0"]["A1"]["votes"] == ["", ""]
    assert got["z1"]["A1"]["votes"] == ["one", "one"]
    assert got["z2"]["A1"]["votes"] == ["two", "two"]
    part["records"]["001"].update(marks=None, issue="exit", usage=None)
    assert p.link(obj, part, rows, ["one", "two"])["z1"]["A1"]["votes"] == [None, "one"]


@pytest.mark.parametrize("mutation", ["missing", "order", "issue", "outside", "shape"])
def test_independent_read_schedule(mutation):
    obj, part, rows = matched()
    if mutation == "missing":
        rows["z1"]["A1"] = None
    elif mutation == "order":
        part["jobs"]["001"][-1] = "z0"
    elif mutation == "issue":
        part["records"]["002"]["issue"] = "events"
    elif mutation == "outside":
        part["records"]["001"]["marks"]["votes"][1] = "invalid"
    else:
        part["seal"]["seal"] = "other"
    with pytest.raises(ValueError):
        p.link(obj, part, rows, ["one", "two"])
