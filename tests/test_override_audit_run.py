import pytest

from scripts import override_audit_run as r


def fake():
    planned = r.t.verified()
    part = {k: planned[k] for k in ("seal", "jobs")}
    part["records"] = {
        k: {
            "marks": {"action": "keep", "sha": "a" * 64},
            "time": 2.0,
            "issue": "",
            "usage": [10, 2, 1],
        }
        for k in part["jobs"]
    }
    return {"input": r.t.DIGEST, "part": part}


def test_three_way_menu_and_held_out_labels():
    packet = fake()
    groups, cost = r.decode(packet)
    assert cost["valid"] == 168 and len(groups) == 42
    j = next(iter(packet["part"]["jobs"]))
    packet["part"]["records"][j]["marks"]["action"] = "hide_votes"
    with pytest.raises(ValueError):
        r.decode(packet)


def test_missing_receipt_not_changed_to_keep():
    packet = fake()
    part = packet["part"]
    j = next(iter(part["jobs"]))
    k, slot = part["jobs"][j]
    part["records"][j].update(issue="exit", marks=None, usage=None)
    groups, cost = r.decode(packet)
    assert groups[k][slot] is None and cost["valid"] == 167
    assert cost["issues"] == {j: "exit"}
