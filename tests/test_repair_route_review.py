"""Replay complete synthetic loop records, never loading a batch or a model response."""

import json
from copy import deepcopy

import pytest
import test_repair_route_capture as capture

from triage import repair_routes, route_mix

cli = capture.cli
baseline_lab = capture.baseline_lab
FIRST, RETEST, ROLLBACK = "r1.t1.first", "r1.t1.retest", "r1.t1.rollback"


@pytest.fixture
def repaired(cli):
    home, cart = capture._body("GET /"), capture._body("GET /cart")
    record, _, _ = cli(home, cart, home, cart, capture._body())
    first, second = record["rounds"]
    assert first["observation_first"] == first["observation"] == second["before"]
    record["injector_log"] = "private-injector"
    first["actions"][0]["result"] = "private-command"
    return record


def _review(record):
    saved = deepcopy(record)
    report = repair_routes.review(record)
    assert record == saved
    assert report["version"] == 1 and report["outcome"] == record["outcome"]
    output = json.dumps(report, allow_nan=False)
    for marker in ("private-", "synthetic", "SYN", "frontend", "restart", "sha256", "http.req.id"):
        assert marker not in output
    return report


def test_retest_and_rollback_compare_with_the_trial_baseline_not_the_last_poll(repaired):
    report = _review(repaired)
    rows = repaired["repair_routes"]["polls"]
    assert report["evidence"] == "recorded" and report["recovery"] == "after_kept_trial"
    assert report["final"] == "r2.t1.first" and report["polls"] == dict.fromkeys(rows, "checked")
    first, second = report["trials"]
    assert (first["round"], first["trial"], first["actions"]) == (1, 1, [1])
    assert first["decision"] == "no_verified_improvement" and first["baseline"] == "initial"
    assert first["effective"] == second["baseline"] == ROLLBACK
    assert second["decision"] == "kept" and second["effective"] == report["final"]
    assert rows[RETEST]["snapshot"] != rows[ROLLBACK]["snapshot"]

    def measurement(old, new, role, before, after):
        comparison = route_mix.compare(
            before, after, before_routes=rows[old]["snapshot"], after_routes=rows[new]["snapshot"]
        )
        return {"poll": new, "role": role, "comparison": comparison}

    a, b = repaired["rounds"]
    assert first["measurements"] == [
        measurement("initial", FIRST, "superseded", a["before"], a["observation_first"]),
        measurement("initial", RETEST, "discarded", a["before"], a["observation"]),
        measurement("initial", ROLLBACK, "rollback", a["before"], a["after_rollback"]),
    ]
    assert second["measurements"] == [
        measurement(ROLLBACK, report["final"], "retained", b["before"], b["observation"])
    ]


def test_wholly_absent_bundle_keeps_http_comparisons_only(repaired):
    rows = repaired.pop("repair_routes")["polls"]
    report = _review(repaired)
    assert report["evidence"] == "aggregate_only"
    assert report["polls"] == dict.fromkeys(rows, "unavailable")
    final = report["trials"][-1]["measurements"][0]["comparison"]
    assert final["http"]["after_recovered"] and final["routes"] == {"state": "unavailable"}


def test_missing_rollback_table_never_falls_back_to_the_discarded_table(cli):
    home = capture._body("GET /")
    record, _, _ = cli(home, home, home, capture._body("GET /", incomplete=True), capture._body())
    report = _review(record)
    discarded, kept = report["trials"]
    assert report["polls"][ROLLBACK] == "unavailable" and report["polls"][RETEST] == "checked"
    assert discarded["measurements"][1]["comparison"]["routes"]["state"] == "checked"
    assert kept["baseline"] == ROLLBACK and report["polls"][kept["effective"]] == "checked"
    assert kept["measurements"][0]["comparison"]["routes"] == {"state": "unavailable"}


def test_unchanged_trial_reuses_prior_rollback_without_inventing_an_observation(baseline_lab):
    baseline_lab.args.verify_each = baseline_lab.args.repair_route_counts = True
    _, record = baseline_lab.run(20, 8, 8, 8, 7, 0, model_calls=2)
    report = _review(record)
    kept, undone, unchanged, last = report["trials"]
    assert report["evidence"] == "recorded" and set(report["polls"].values()) == {"unavailable"}
    assert kept["effective"] == undone["baseline"] == FIRST
    assert unchanged["decision"] == "unchanged" and unchanged["measurements"] == []
    assert undone["effective"] == unchanged["baseline"] == unchanged["effective"] == "r1.t2.rollback"
    assert last["baseline"] == unchanged["effective"] and report["final"] == "r2.t2.first"


def test_recovery_after_execution_failure_has_only_a_rollback(baseline_lab):
    baseline_lab.args.repair_route_counts = True
    _, record = baseline_lab.run(20, 0, execution_error=True, model_calls=1)
    report = _review(record)
    assert report["recovery"] == "after_rollback" and report["final"] == ROLLBACK
    (trial,) = report["trials"]
    (sample,) = trial["measurements"]
    assert trial["decision"] == "execution_failed" and sample["role"] == "rollback"
    assert set(report["polls"]) == {"initial", ROLLBACK}


def test_batch_retained_only_on_retest(baseline_lab):
    baseline_lab.args.repair_route_counts = True
    _, record = baseline_lab.run(20, 18, 0, model_calls=1)
    report = _review(record)
    (trial,) = report["trials"]
    assert trial["actions"] == [1, 2] and trial["effective"] == report["final"] == RETEST
    assert [m["role"] for m in trial["measurements"]] == ["superseded", "retained"]


@pytest.mark.parametrize("reply,reason", [("empty", "agent_stopped"), ("broken", "no_plan")])
def test_stopping_without_actions_does_not_supply_a_measurement(baseline_lab, reply, reason):
    _, record = baseline_lab.run(20, reply=reply, model_calls=1)
    report = _review(record)
    assert report["outcome"] == reason and report["recovery"] == "not_recovered"
    assert report["trials"] == [] and report["final"] == "initial"


@pytest.mark.parametrize("healthy", [True, False])
def test_initial_success_or_all_actions_rejected(cli, healthy):
    record, _, _ = cli(capture._body(None if healthy else "GET /"), deployment="loadgenerator")
    report = _review(record)
    assert report["recovery"] == ("initial_observation" if healthy else "not_recovered")
    assert report["trials"] == [] and report["final"] == "initial" and report["polls"] == {"initial": "checked"}


@pytest.mark.parametrize(
    "change", ["missing", "extra", "swap", "identical", "tamper", "null", "outcome", "trial"]
)
def test_reject_incomplete_crossed_or_contradictory_history(repaired, change):
    rows = repaired["repair_routes"]["polls"]
    if change == "missing":
        del rows[FIRST]
    elif change == "extra":
        rows["r2.t1.rollback"] = rows[ROLLBACK]
    elif change == "swap":
        rows[FIRST], rows[RETEST] = rows[RETEST], rows[FIRST]
    elif change == "identical":
        assert rows[FIRST]["snapshot"] == rows[ROLLBACK]["snapshot"]
        rows[FIRST], rows[ROLLBACK] = rows[ROLLBACK], rows[FIRST]
    elif change == "tamper":
        rows[FIRST]["snapshot"] = rows[RETEST]["snapshot"]
    elif change == "null":
        repaired["repair_routes"] = None
    elif change == "outcome":
        repaired["outcome"] = "resolved_without_verified_fix"
    else:
        repaired["rounds"][0]["trials"][0]["kept"] = True
    saved = deepcopy(repaired)
    with pytest.raises(ValueError):
        repair_routes.review(repaired)
    assert repaired == saved
