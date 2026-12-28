import io

import pytest

from scripts import handoff_route_eval as ev


def fixture():
    key = ("FV03", "sol")
    labels = {(*key, 2): False, (*key, 3): True, (*key, 4): None}
    previous = {(*k, j): None for k in labels for j in (1, 2)}
    jobs = []
    for j in (1, 2):
        for arm, decisions in (
            ("facts", ["keep", "wait", "wait" if j == 1 else "history"]),
            ("standard", ["human", "history", "wait"]),
            ("split", ["keep", "wait", "wait"]),
        ):
            jobs.append(
                {
                    "case": key[0],
                    "author": key[1],
                    "arm": arm,
                    "rep": j,
                    "choices": {str(i): v for i, v in enumerate(decisions, 2)},
                }
            )
    return jobs, labels, previous


def test_only_agreed_references_and_human_defers():
    rows = ev.results(*fixture())
    assert len(rows) == 36
    assert all(r["reference"] is None for r in rows if r["item"] == 4)
    assert not any(r["exit_root"] for r in rows if r["arm"] == "human")
    assert sum(r["lost_true"] for r in rows if r["arm"] == "wait") == 2
    assert sum(r["parked_wait"] for r in rows if r["arm"] == "standard") == 2
    assert sum(r["parked_wait"] for r in rows if r["arm"] == "split") == 0
    assert [(r["low"], r["high"]) for r in ev.metrics(rows)["standard"]] == [
        (0, 1),
        (0, 1),
    ]
    s = io.StringIO()
    ev.publish(rows, s)
    assert len(s.getvalue().splitlines()) == 37


def test_reject_missing_or_duplicate_decision():
    jobs, labels, previous = fixture()
    for changed in (jobs[:-1], jobs + jobs[:1]):
        with pytest.raises(ValueError):
            ev.results(changed, labels, previous)
    jobs[-1]["choices"]["2"] = None
    rows = ev.results(jobs, labels, previous)
    assert sum(r["invalid"] for r in rows) == 1
    assert ev.metrics(rows)["standard"][1]["high"] == 0
