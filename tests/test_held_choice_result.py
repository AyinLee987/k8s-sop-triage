import csv
from io import StringIO

import pytest

from scripts import held_choice_table as table

r = table.result


def simulated(monkeypatch):
    plan = {
        "passes": [{"jobs": {"001": ["x", "T"], "002": ["x", "M"], "003": ["x", "N"]}}]
    }
    monkeypatch.setattr(r.t, "verified", lambda: plan)
    monkeypatch.setattr(
        r,
        "cases",
        lambda _: {
            "x": {"T": "alpha", "M": "beta", "target": "alpha", "interface": "alpha"}
        },
    )
    monkeypatch.setattr(r.t.lock.r.data, "keys", lambda: ["alpha", "beta"])

    def send(name):
        return {
            "marks": {"service": name, "dispatch": "send"},
            "issue": "",
            "usage": [6, 1, 3],
            "time": 1,
        }

    return {
        "input": r.t.DIGEST,
        "rep": 1,
        "records": {"001": send("alpha"), "002": send("beta"), "003": send("alpha")},
    }


def test_archive_and_table_are_reproducible():
    result = r.verified()
    assert not result["decision"]["repeat"]
    assert table.render(result) == table.DOC.read_text(encoding="utf8")
    assert (
        len(result["rows"]) * len(result["answers"])
        == len(table.render(result).splitlines()) - 1
    )


def test_reverse_needed_and_no_false_replication(monkeypatch):
    packet = simulated(monkeypatch)
    data = r.score([packet])
    assert data["decision"]["repeat"]
    assert data["usage"][0]["tokens"] == [18, 3, 9]
    row = next(csv.DictReader(StringIO(table.render(data))))
    assert row["strong"] == "True" and row["replicated"] == ""
    assert row["M_outcome"] == "wrong" and row["N_outcome"] == "correct"


def test_failed_conversation_keeps_slot_without_answer(monkeypatch):
    packet = simulated(monkeypatch)
    packet["records"]["003"].update(marks=None, issue="events", usage=None)
    data = r.score([packet])
    assert data["decision"]["passes"][0]["incomplete"] == ["x"]
    assert not data["decision"]["repeat"]
    row = next(csv.DictReader(StringIO(table.render(data))))
    assert row["N_outcome"] == "missing" and row["N_action"] == ""
    assert row["all_valid"] == "False"


def test_wrong_arm_or_seal_is_rejected(monkeypatch):
    packet = simulated(monkeypatch)
    with pytest.raises(ValueError):
        r.score([{**packet, "input": "other"}])
    with pytest.raises(ValueError):
        r.score([{**packet, "rep": 2}])
    del packet["records"]["002"]
    with pytest.raises(ValueError):
        r.score([packet])
