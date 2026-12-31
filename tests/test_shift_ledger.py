"""R418. Public handoff inputs, sealing and order."""

import json

import pytest

from scripts import shift_ledger as t


def test_expansion_never_reveals_next_minute():
    series = t.inputs()["s01"]["series"]
    first, second, third = series
    assert list(map(len, series)) == [15, 23, 31]
    assert third[:23] == second and second[:15] == first
    assert first[-1] == [112, "db_007"] and second[15] == [113, "db_007"]
    assert "113" not in t.prompt(first)
    assert all("2020-" not in t.prompt(r) for r in series)


def test_no_padding_when_unavailable():
    with pytest.raises(ValueError):
        t.extract({20: ("suggest", "db_007")}, 20)


def test_stale_answer_carried_forward_without_private_payload():
    plan = t.verified()
    seen = []

    def callback(j, task):
        k, i = task.jobs[j]
        body = json.loads(task.prompts[j].splitlines()[-1])
        if i:
            assert body["上次登记"] == {
                "status": "past",
                "db": "db_012",
                "minute": "40",
                "claim": "closed",
            }
        else:
            assert "上次登记" not in body
        assert body["分钟记录"] == plan["cases"][k]["series"][i]
        seen.append((k, i))
        marks = task.decode(
            j,
            {
                "status": "past",
                "db": "db_012",
                "minute": "40",
                "claim": "closed",
                "evidence": "unused",
            },
        )
        return {
            "seal": task.seal(),
            "jobs": task.jobs,
            "records": {j: {"issue": "", "marks": marks, "usage": [1, 1, 0]}},
        }

    packet, answers = t.sequence(plan, callback)
    assert len(packet["parts"]) == len(set(seen)) == 15
    assert answers["s05"][2]["db"] == "db_012"
    with pytest.raises(ValueError):
        t.sequence(plan, lambda j, task: {**callback(j, task), "seal": None})


def test_call_failure_stops():
    with pytest.raises(ValueError):
        t.answer({"issue": "exit"})
