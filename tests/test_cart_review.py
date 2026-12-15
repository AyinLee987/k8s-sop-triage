"""Counterfactual changes are made without the lab's score key or hidden observations."""

import json

import pytest
from test_business_challenge import run_ticket, source

from experiments.business import challenge as c
from experiments.business import repair
from triage.cart_review import audit


@pytest.fixture
def run(tmp_path):
    batch, attempts = tmp_path / "suite", tmp_path / "original"
    c.build(source(tmp_path / "source"), batch, 31)
    for ticket in (batch / "tasks").iterdir():
        run_ticket(batch, ticket.name, attempts)
    return batch, attempts


def traces(attempts):
    for path in attempts.iterdir():
        yield path, [json.loads(s) for s in path.read_bytes().splitlines()]


def save(path, rows):
    path.write_bytes(b"".join(map(c._encode, rows)))


def test_no_changes_to_good_diagnoses_or_source_and_no_key_access(run, tmp_path):
    batch, attempts = run
    snap = repair.fingerprint(attempts)
    key = batch / "private/answers.json"
    key.rename(batch / "private/hidden")
    branch = tmp_path / "revised"
    summary = repair.repair(batch, attempts, branch)
    assert summary == {"attempts": 15, "changed": 0, "invalid": 0, "additional_queries": 0, "needs_evidence": 0}
    assert snap == repair.fingerprint(attempts) == repair.fingerprint(branch / "attempts")
    with pytest.raises(FileExistsError):
        repair.repair(batch, attempts, branch)


def test_sampling_absence_is_not_proof_of_omission(run, tmp_path):
    batch, attempts = run
    for p, rows in traces(attempts):
        if rows[-1]["request"]["mechanism"] == c.UNKNOWN:
            rows[-1]["request"].update(object="checkoutservice", mechanism="missing_call")
            save(p, rows)
    branch = tmp_path / "revised"
    assert repair.repair(batch, attempts, branch)["changed"] == 4
    stats = repair.compare(batch, attempts, branch)
    assert stats["overclaim"] == [4, 0] and stats["joint"] == [11, 15]
    assert stats["corrected"] == 4 and stats["regressed"] == 0
    for file in (branch / "reviews").iterdir():
        report = json.loads(file.read_bytes())
        if report["changed"]:
            assert report["submission_step"] == 4 and report["decision"]["first_sufficient_step"] == 3
            assert report["decision"]["support_steps"] == [1, 2, 3]
            assert report["decision"]["reason"] == "absence_under_sampling"
    next(attempts.iterdir()).write_bytes(b"")
    with pytest.raises(ValueError, match="stale"):
        repair.compare(batch, attempts, branch)


def test_removing_observation_only_allows_repair_with_an_explicit_budget(run, tmp_path):
    batch, attempts = run
    for p, rows in traces(attempts):
        if rows[-1]["request"]["mechanism"] == c.UNKNOWN:
            rows.pop(-2)
            rows[-1]["request"].update(object="checkoutservice", mechanism="missing_call", events=[])
            save(p, rows)
    offline, assisted = tmp_path / "offline", tmp_path / "assisted"
    assert repair.repair(batch, attempts, offline)["needs_evidence"] == 4
    assert repair.compare(batch, attempts, offline)["joint"] == [11, 11]
    stats = repair.repair(batch, attempts, assisted, extra_queries=1)
    assert stats["additional_queries"] == stats["changed"] == 4
    assert repair.compare(batch, attempts, assisted)["joint"] == [11, 15]


def test_readded_and_wrong_session_can_be_corrected_with_visible_evidence(run, tmp_path):
    batch, attempts = run
    for p, rows in traces(attempts):
        if rows[-1]["request"]["mechanism"] in {"readded", "wrong_key", "failed_write"}:
            rows[-1]["request"].update(object="cartservice", mechanism="ack_without_effect")
            save(p, rows)
    out = tmp_path / "review"
    assert repair.repair(batch, attempts, out)["changed"] == 6
    stats = repair.compare(batch, attempts, out)
    assert stats["joint"] == [9, 15] and stats["false_alarm"] == [2, 0]


def test_tampering_and_invalid_runs_do_not_get_a_free_retry(run, tmp_path):
    batch, attempts = run
    items = iter(traces(attempts))
    path, rows = next(items)
    rows[0]["reply"] = {"matches": []}
    save(path, rows)
    second, other = next(items)
    save(second, other[:-1])
    out = tmp_path / "review"
    summary = repair.repair(batch, attempts, out, extra_queries=5)
    assert summary["invalid"] == 2 and summary["additional_queries"] == 0
    assert repair.compare(batch, attempts, out)["joint"] == [13, 13]


def test_spent_budget_and_unknown_context():
    task = {"session": "a"}
    assert audit(task, [], {})["query"] == {"op": "session", "value": "a"}
    rows = [{"request": {"op": "request", "value": "x"}, "reply": {"matches": []}}] * c.LIMIT
    rows.append({"request": {"op": "submit"}, "reply": {"received": True}})
    revised, report = repair.branch(task, rows, lambda _: {"matches": []}, 1)
    assert report["additional_calls"] == [] and revised == rows
    assert report["decision"]["state"] == "evidence_required"
