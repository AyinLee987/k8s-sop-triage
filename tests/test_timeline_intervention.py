"""The review policy only sees the ticket and responses available at each branch."""

import json
import random

import pytest
from test_business_challenge import source
from test_business_timeline import drive, solve

from experiments.business import challenge, demo, intervention, repair, timeline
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


def _synthetic(case):
    """Keep public replies linked to the synthetic store so edits also pass integrity checks."""
    flows = {k: task["rpc"] for k, task in demo.fixtures().items()}
    task, store, _ = timeline._scene(random.Random(0), flows, case)
    agent = solve(task)
    request = next(agent)
    rows = []
    while request["op"] != "submit":
        reply = timeline.query(store, request)
        rows.append({"request": request, "reply": reply})
        request = agent.send(reply)
    rows.append({"request": request, "reply": {"received": True}})
    return task, store, rows


@pytest.mark.parametrize("retry", ["none", "error", "ack", "ok"])
def test_retry_must_attest_the_original_argument_even_if_rpc_failed(retry):
    task, store, rows = _synthetic(timeline.Case("B03", retry=retry))
    assert rows[3]["request"]["op"] == "retries"
    clear = rows[3]["request"]["value"]
    other = "a" * 24
    assert other != task["session"]
    store["key"][clear][0]["session"] = other
    # A private store change alone must not affect a public decision.
    query = lambda q: timeline.query(store, q)
    assert intervention.replay(task, rows, query)[1]["state"] == "keep"
    store["retries"][clear][0]["session"] = other
    output, result = intervention.replay(task, rows, query)
    assert result["state"] == "resubmit" and result["branch_queries"] == 0
    assert output[-1]["request"]["mechanism"] == "wrong_key"
    assert output[-1]["request"]["object"] == "checkoutservice"


@pytest.mark.parametrize("revision", [None, 2])
def test_old_prompt_without_attested_session_cannot_upgrade_or_downgrade_a_record(revision):
    task, store, rows = _synthetic(timeline.Case("B03", retry="ack"))
    if revision is None:
        task.pop("prompt_revision")
    else:
        task["prompt_revision"] = revision
    rows[3]["reply"]["matches"][0].pop("session")
    for decision in [("cartservice", "ack_without_effect"), (None, "insufficient_evidence")]:
        rows[-1]["request"].update(object=decision[0], mechanism=decision[1])
        output, result = intervention.replay(task, rows, lambda q: timeline.query(store, q), True)
        assert output == rows and not result["changed"]
        assert result["state"] == "abstain" and result["issue"] == "legacy_evidence"
        assert result["step"] is None and result["retained_queries"] == len(rows) - 1
        assert result["branch_queries"] == 0


@pytest.mark.parametrize("branch", [False, True])
def test_missing_retry_argument_prevents_attribution_even_on_a_replayed_branch(branch):
    task, store, rows = _synthetic(timeline.Case("B03", retry="ack"))
    rows[3]["reply"]["matches"][0].pop("session")
    if branch:
        rows[3]["request"]["op"] = "key"
        rows[3]["reply"] = timeline.query(store, rows[3]["request"])
    rows[-1]["request"].update(object=None, mechanism="insufficient_evidence")
    output, result = intervention.replay(task, rows, lambda q: timeline.query(store, q), branch)
    assert output == rows and not result["changed"]
    assert result["state"] == "abstain" and result["issue"] == "insufficient_evidence"
    assert result["branch_queries"] == int(branch)


@pytest.mark.parametrize("case", [timeline.Case("B00", readd=True), timeline.Case("B03", retry="ok", readd=True)])
def test_add_without_a_prior_empty_read_cannot_prove_residue_or_recovery(case):
    task, store, rows = _synthetic(case)
    events = store["activity"][task["session"]][0]["events"]
    paid = next(e["tick"] for e in store["ledger"][task["session"]] if e["request"] == rows[-1]["request"]["paid"])
    events[:] = [e for e in events if not (e["tick"] > paid and e.get("lines") == 0)]
    assert [e["method"] for e in events if e["tick"] > paid] == [challenge.ADD, challenge.READ]
    output, result = intervention.replay(task, rows, lambda q: timeline.query(store, q))
    assert result["state"] == "resubmit"
    assert output[-1]["request"]["object"] is None
    assert output[-1]["request"]["mechanism"] == "insufficient_evidence"
    assert intervention.replay(task, output, lambda q: timeline.query(store, q))[1]["state"] == "keep"


def test_failed_read_does_not_confirm_recovery_even_with_zero_lines():
    task, store, rows = _synthetic(timeline.Case("B03", retry="ok"))
    store["activity"][task["session"]][0]["events"][-1]["status"] = "Unavailable"
    rows[-1]["request"].update(object=None, mechanism="insufficient_evidence")
    output, result = intervention.replay(task, rows, lambda q: timeline.query(store, q))
    assert output == rows and result["state"] == "abstain"
