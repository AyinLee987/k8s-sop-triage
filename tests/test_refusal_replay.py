"""Handmade Holmes tool messages. No access to the archived cohort or a cluster."""

import copy
import json

import pytest
from test_frontend_failures import REFUSAL
from test_visible_failures import CODE, METHOD, PATH, POD, logs, pair, record

from experiments.business import refusal_replay as replay

RUN = "FL03-r1"


def example():
    first, last = pair()
    shared = {METHOD: "POST", PATH: "/cart/checkout"}
    return {**first, **shared, "error": REFUSAL}, {**last, **shared}


def view(*pages):
    return record(*([page] for page in pages), obj="frontend")


def test_one_real_pair_per_page_is_required_and_mutations_never_leave_the_report():
    error, complete = example()
    raw = view(
        logs(error), logs(complete), logs(*(POD + "/server: " + json.dumps(r) for r in (error, complete)))
    )
    old = copy.deepcopy(raw)
    report = replay.audit([(RUN, raw)])
    assert old == raw
    assert report["counts"] == {
        "runs": 1,
        "visible_pages": 3,
        "validated_pages": 3,
        "unusable_pages": 0,
        "ambiguous_pages": 0,
        "user_completion_occurrences": 2,
        "checkout_500_occurrences": 2,
        "paired": 1,
        "error_only": 1,
    }
    assert report["locations"] == [
        {"run": RUN, "call": 1, "visible_from": 2, "error_line": 1, "completion_line": None},
        {"run": RUN, "call": 3, "visible_from": 4, "error_line": 1, "completion_line": 2},
    ]
    results = report["discounted"]
    assert set(results) == {
        "original",
        "reordered",
        "duplicate",
        "method",
        "session",
        "time",
        "conflict",
        "quoted",
    }
    for key, measurement in results.items():
        assert measurement == {
            "trials": 1,
            "id_only": 1,
            "current": int(key in ("original", "reordered", "duplicate")),
        }
    for marker in (POD, "synthetic-id", "private-browser", "2026-", "visa_electron", "unavailable", "/cart"):
        assert marker not in json.dumps(report)


def test_bad_envelope_or_ambiguous_page_cannot_be_cherry_picked():
    error, complete = example()
    bad = view(
        logs(error, complete, total=1),
        logs(error, complete, {**complete, CODE: 200}),
        logs(error, error, complete),
        logs(error, {**error, "error": "unavailable"}, complete),
    )
    report = replay.audit([(RUN, bad)])
    assert report["counts"]["validated_pages"] == 3
    assert report["counts"]["unusable_pages"] == 1 and report["counts"]["ambiguous_pages"] == 1
    assert not report["discounted"] and not report["locations"]


def test_only_verified_original_learning_records_can_supply_pages():
    raw = view(logs(*example()))
    for name, trace in (("unknown", raw), (RUN, {**raw, "before": {"traffic_scope": "user-v2"}})):
        with pytest.raises(ValueError):
            replay.audit([(name, trace)])


def test_offline_cli_does_not_overwrite_a_result(tmp_path, monkeypatch):
    class Source:
        stem = RUN

    monkeypatch.setattr(replay.trajectory_cost, "sources", lambda _: [Source()])
    monkeypatch.setattr(replay, "read_response", lambda _: view(logs(*example())))
    dest = tmp_path / "trial.json"
    replay.main(["--out", str(dest)])
    data = dest.read_bytes()
    assert json.loads(data)["counts"]["paired"] == 1
    with pytest.raises(SystemExit) as exit_code:
        replay.main(["--out", str(dest)])
    assert exit_code.value.code == 2 and dest.read_bytes() == data
