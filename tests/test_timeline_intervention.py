"""The review policy only sees the ticket and responses available at each branch."""

import json

import pytest
from test_business_challenge import source
from test_business_timeline import drive

from experiments.business import challenge, intervention, repair, timeline
from triage.timeline_review import locate


@pytest.fixture
def batch(tmp_path):
    root = tmp_path / "batch"
    attempts = tmp_path / "attempts"
    timeline.build(source(tmp_path / "source"), root, seed=20261215)
    for entry in (root / "tasks").iterdir():
        drive(root, entry.name, attempts)
    return root, attempts


def all_rows(batch):
    root, attempts = batch
    for path in attempts.iterdir():
        task, store = challenge._load_scene(root, path.stem)
        yield path, task, store, [json.loads(line) for line in path.read_bytes().splitlines()]


def save(path, rows):
    path.write_bytes(b"".join(map(challenge._encode, rows)))


def test_control_preserved_even_without_answers(batch, tmp_path):
    root, attempts = batch
    (root / "private/answers.json").rename(tmp_path / "withheld.json")
    out = tmp_path / "new"
    result = intervention.run(root, attempts, out, allow_branch=True)
    assert result == {"states": {"keep": 15}, "issues": {}, "branch_queries": 0}
    assert repair.fingerprint(attempts) == repair.fingerprint(out / "attempts")


def test_final_order_reference_needs_no_new_observations(batch, tmp_path):
    root, attempts = batch
    changed = 0
    for path, task, _, rows in all_rows(batch):
        report = rows[-1]["request"]
        if report["paid"] == report["latest"]:
            continue
        report["paid"] = report["latest"]
        save(path, rows)
        changed += 1
        assert locate(task, rows) == {"issue": "wrong_paid_reference", "step": 5}
    assert changed > 0
    out = tmp_path / "new"
    result = intervention.run(root, attempts, out)
    assert result["branch_queries"] == 0 and result["states"]["resubmit"] == changed
    grade = repair.compare(root, attempts, out, scorer=timeline.score)
    assert grade["corrected"] == changed and grade["regressed"] == 0


def test_replacing_last_query_is_an_intervention_not_an_offline_correction(batch, tmp_path):
    root, attempts = batch
    changed = 0
    for path, task, store, rows in all_rows(batch):
        lookup = rows[3]
        if lookup["request"]["op"] == "key":
            continue
        lookup["request"]["op"] = "key"
        lookup["reply"] = timeline.query(store, lookup["request"])
        rows[4]["request"].update(events=[], object=None, mechanism="insufficient_evidence")
        save(path, rows)
        changed += 1
        # The diagnosis is already possible before reading this response or the final report.
        cut = {"issue": "wrong_evidence_channel", "step": 4}
        assert locate(task, rows[:3] + [{"request": lookup["request"]}]) == cut
    assert changed > 0
    original = repair.fingerprint(attempts)
    offline = tmp_path / "existing"
    assert intervention.run(root, attempts, offline)["states"]["needs_replay"] == changed
    assert repair.fingerprint(offline / "attempts") == original
    out = tmp_path / "branched"
    assert intervention.run(root, attempts, out, True)["branch_queries"] == changed
    grade = repair.compare(root, attempts, out, scorer=timeline.score)
    assert grade["corrected"] == changed and grade["regressed"] == 0
    for path, _, _, rows in all_rows(batch):
        output = (out / "attempts" / path.name).read_bytes().splitlines()
        assert [json.loads(line) for line in output[:3]] == rows[:3]
        assert len(output) == 5


def test_unseen_duplicate_and_tampered_calls(batch):
    _, task, store, rows = next(all_rows(batch))
    bad = [rows[0], rows[0], *rows[2:]]
    assert locate(task, bad) == {"step": 2, "issue": "duplicate_query"}
    replayed, report = intervention.replay(task, bad, lambda q: timeline.query(store, q), True)
    assert report["branch_queries"] == 3 and len(replayed) == 5
    rows[0]["reply"] = {"matches": []}
    with pytest.raises(ValueError, match="stale"):
        intervention.replay(task, rows, lambda q: timeline.query(store, q), True)


def test_never_calls_first_valid_investigation_order_an_error(batch):
    _, task, store, rows = next(all_rows(batch))
    rows[2], rows[0] = rows[0], rows[2]  # Trace before ledger is possible by guessing an id.
    output, verdict = intervention.replay(task, rows, lambda q: timeline.query(store, q), True)
    assert output == rows and verdict["state"] == "abstain"
    rows[1], rows[2] = rows[2], rows[1]  # Activity, ledger, trace is fully grounded.
    output, verdict = intervention.replay(task, rows, lambda q: timeline.query(store, q), True)
    assert output == rows and verdict["state"] == "keep"
