"""Can the wrong third tool give a real result but still miss the required witness?

These controlled substitutions start with the *authored* trajectory. The
downstream diagnosis is held fixed to measure score components, not re-solved.
"""

from collections import Counter
from copy import deepcopy
from pathlib import Path

from experiments.business import challenge, demo, intervention, lab, timeline
from experiments.business.timeline_session import _read, _replay
from triage import timeline_review


def _substitutions(rows):
    ledger, trace, control, activity, final = rows
    assert [row["request"]["op"] for row in (ledger, trace, activity, final)] == [
        "ledger",
        "trace",
        "activity",
        "submit",
    ]
    paid = trace["request"]["value"]
    clears = [e for e in trace["reply"]["matches"] if e["method"] == challenge.EMPTY]
    if not clears:
        assert control["request"]["op"] == "capture"
        return
    (clear,) = clears
    yield {"op": "capture", "value": paid}
    if clear["status"] == "FailedPrecondition":
        yield {"op": "key", "value": clear["id"]}


def _change(task, store, rows, request):
    prefix = rows[:2]
    expected = {"state": "flag", "step": 3, "issue": "wrong_evidence_channel"}
    assert timeline_review.pending(task, prefix, request) == expected
    receipt = timeline.query(store, request)
    (replacement,) = receipt["matches"]
    (before,) = rows[2]["reply"]["matches"]
    assert before["id"] != replacement["id"]
    altered = deepcopy(rows)
    altered[2] = {"request": request, "reply": receipt}
    refs = altered[-1]["request"]["events"]
    refs[refs.index(before["id"])] = replacement["id"]
    assert altered[:2] == prefix and altered[3] == rows[3]
    assert timeline_review.changed_fields(altered[-1]["request"], rows[-1]["request"]) == ["events"]
    return altered


def _variants(task, store, rows, altered):
    def query(req):
        return timeline.query(store, req)

    closed, keep = intervention.replay(task, altered, query, False)
    assert closed == altered and keep["state"] == "needs_replay" and keep["branch_queries"] == 0
    fork, result = intervention.replay(task, altered, query, True)
    assert result["state"] == "branch" and result["step"] == 3
    assert fork[:2] == rows[:2] and result["branch_queries"] == 2
    assert fork[2:4] == [rows[3], rows[2]]  # same two witnesses, exchanged order
    assert timeline_review.changed_fields(fork[-1]["request"], rows[-1]["request"]) == []
    return {"original": rows, "substitution": altered, "closed": closed, "fork": fork}


def test_nonempty_alternative_reports_and_same_budget_branches(tmp_path):
    record = _read(Path(__file__).with_name("fixtures") / "timeline_authors.json")
    assert timeline._digest(record) == "b6fa6d35c9ab3cacb6440e5cf3efe949f75c5d44a2c48143222e28e47629b4f4"
    batch = tmp_path / "batch"
    lab.export(demo.fixtures(), tmp_path / "source")
    assert timeline.build(tmp_path / "source", batch, record["seed"]) == 15
    names = sorted(p.name for p in (batch / "tasks").iterdir())
    frozen = []
    for i, group in enumerate(record["groups"]):
        for j, k in enumerate("ABCDE"):
            name = names[i * 5 + j]
            commands = [r[k] for r in group["rounds"]]
            task, rows = _replay(batch, name, commands)
            ticket, store = challenge._load_scene(batch, name)
            assert task == ticket
            for request in _substitutions(rows):
                modified = _change(task, store, rows, request)
                variants = _variants(task, store, rows, modified)
                frozen.append((name, request["op"], variants))
    assert len({name for name, _, _ in frozen}) == 12
    assert Counter(op for _, op, _ in frozen) == {"capture": 12, "key": 6}
    answers = _read(batch / "private" / "answers.json")["answers"]
    for name, _, variants in frozen:
        task, store = challenge._load_scene(batch, name)
        key = answers[name]
        assert timeline._digest([task, store]) == key["digest"]
        for mode, rows in variants.items():
            result = timeline._grade(rows, store, key)
            assert result["valid"] and result["queries"] == 4
            assert all(result[k] for k in ("paid", "latest", "object", "mechanism"))
            restored = mode in {"original", "fork"}
            assert result["joint"] == result["evidence"] == restored
            assert not result["overclaim"] and not result["false_alarm"]
