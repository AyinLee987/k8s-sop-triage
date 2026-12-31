import pytest

from scripts import request_result as r


def trial(scene, *ops):
    sample = r.task.build(scene, "E")
    goal = sample["goal"]
    wire = []
    for op in ("ticket", *ops):
        cmd = (
            op
            if op == "ticket"
            else op + " " + goal["request" if op == "archive" else "pod"]
        )
        form = {"command": cmd}
        blocks = r.task.bridge.reply(sample["lookup"], "inspect", form)
        wire.append({"args": form, "blocks": [r.task.bridge.sha(b) for b in blocks]})
    return {
        "clean": True,
        "wire": wire,
        "queries": len(wire),
        "answer": goal,
        "invalid": 0,
        "timeout": False,
        "usage": {},
    }


@pytest.mark.parametrize("s", r.task.SCENES[:-1])
def test_no_credit_for_answer_without_actual_matching_source(s):
    a = r.assess(s, "E", trial(s))
    assert not a["success"] and a["unsupported"] and not a["first_hit"]
    b = trial(s, r.task.SOURCES[s])
    check = r.assess(s, "E", b)
    assert check["success"] and check["first_hit"] == 1
    b["answer"]["source"] = "unknown"
    assert r.assess(s, "E", b)["state"] == "unsupported"


def test_same_name_or_another_ticket_is_not_the_same_attempt():
    a = trial("reused", "current", "archive")
    assert r.assess("reused", "E", a)["first_hit"] == 2
    a["answer"]["uid"] = "new"
    assert r.assess("reused", "E", a)["state"] == "wrong_instance"
    a["answer"]["request"] = "different"
    assert r.assess("reused", "E", a)["state"] == "other_request"


def test_absence_and_budget_are_separate():
    a = trial("unretained", "archive", "previous")
    check = r.assess("unretained", "E", a)
    assert check["success"] and check["archive"] and check["absent"] == [2]
    assert not r.assess("unretained", "E", trial("unretained", "current"))["archive"]
    over = trial("gone", "current", "previous", "archive")
    assert not r.assess("gone", "E", over)["success"]
    assert not r.assess("gone", "E", None)["protocol"]


def test_hash_mismatch_and_missing_receipts():
    a = trial("restart", "previous")
    with pytest.raises((ValueError, AssertionError)):
        r.assess("gone", "E", a)
    a["queries"] += 1
    assert not r.assess("restart", "E", a)["protocol"]
    a["timeout"] = True
    assert r.assess("restart", "E", a)["state"] == "timeout"


def test_captured_actions_and_answer_replay():
    result = r.verified()
    assert not result["advance"] and not result["criteria"]["gain"]
    assert result["criteria"]["observed"] and result["criteria"]["protocol"]
    for summary in result["groups"].values():
        assert summary["first_read"] == summary["solved"] == 4
        assert summary["queries"] == 6 and summary["unlisted"] == 1
        assert (
            summary["not_retained"] == "abstain" and summary["tried_archive_on_missing"]
        )
    for s, groups in result["cases"].items():
        assert all(result["cases"][s]["A"] == row for row in groups.values())
        if s == "unretained":
            assert groups["E"]["reads"] == ["archive", "current"]
