"""Synthetic R318 handoffs, schedule and blind grading. Never start a session."""

import json
from copy import deepcopy
from random import Random

import pytest

from scripts import jitter_sessions as trial


def paper():
    rows = [
        {
            "service": service,
            "container": "server",
            "mode": "grpc",
            "status": "ok",
            "success": 12,
            "failed": 0,
            "unknown": 0,
            "slow": 0,
        }
        for service in sorted(trial.audit.fx.PORTS)
    ]
    rows.append({**rows[0], "service": "frontend", "mode": "httpGet"})
    baseline = {"rows": deepcopy(rows), "interval_s": 180}
    rows[0].update(status="failed", failed=1, slow=None)
    counts = {
        "success": 12,
        "failed": 1,
        "unknown": 0,
        "count": 12,
        "inf": 12,
        "le": 3,
        "slow": 9,
    }
    return {
        "ticket": trial.q.hp.PROD_FRAME_V3 + trial.q.hp.FORMAT_V4,
        "answer": "原稿",
        "probe": {"rows": rows, "interval_s": 180, "offsets": [0, 0, 0, 0]},
        "baseline": baseline,
        "recovered": [{"index": 1, "service": rows[0]["service"], "counter": counts}],
        "observed": {
            "passed_to_grader": True,
            "usage": [],
            "elapsed": 45,
            "timeout": False,
            "queries": {
                "calls": 1,
                "failed": 0,
                "complete": 1,
                "logs": 0,
                "filtered": 0,
                "repeat": 0,
            },
        },
        "access": {"leak": False},
        "connections": {
            w: {
                name: {
                    "fast": 12 - i,
                    "slow": i,
                    "unknown": 0,
                    "connect_median_ms": 2.5 if i < 6 else 182.5,
                    "rtt_median_ms": 2 if i < 6 else 182,
                    "retransmitted": 0,
                }
                for i, name in enumerate(sorted(trial.audit.fx.PORTS), start)
            }
            for start, w in enumerate(("healthy", "incident"))
        },
        "absent": [],
        "choices": {},
        "before": {},
        "modes": {},
        "scope": {},
        "clocks": {},
        "archive": {},
        "simple": "DO_NOT_PASS_TO_REVIEWER",
        "cues": {"group": "DO_NOT_PASS_TO_REVIEWER"},
    }


def test_only_extra_information_is_paired_endpoint_values_and_legend():
    data = paper()
    saved = deepcopy(data)
    f = trial.prompt(data, "F")
    assert f == trial.p.prompt(data, "F")
    g = trial.prompt(data, "G")
    assert "DO_NOT_PASS_TO_REVIEWER" not in g
    obj = json.loads(g.removeprefix(trial.q.REQUEST))
    table = obj["附表"]
    assert table["说明"].endswith(trial.TCP_NOTE)
    table["说明"] = table["说明"].removesuffix(trial.TCP_NOTE)
    seen = []
    for row in table["rows"].values():
        if row["mode"] == "grpc":
            service = row["service"]
            seen.append(service)
            assert row.pop("独立TCP建连") == {
                w: view[service] for w, view in data["connections"].items()
            }
    assert len(seen) == len(set(seen)) == 9
    assert table["rows"]["E01"]["成功中超过100ms次数"] == 9
    assert obj == json.loads(f.removeprefix(trial.q.REQUEST))
    assert data == saved


def test_missing_window_keeps_f_and_ineligible_originals_are_excluded():
    papers = {k: paper() for k in trial.CASES}
    papers["H01"]["connections"]["healthy"] = None
    papers["H02"]["connections"]["incident"] = None
    papers["H03"]["access"]["leak"] = True
    papers["H04"]["observed"]["passed_to_grader"] = False
    papers["H04"]["answer"] = None
    for case in ("H01", "H02"):
        with pytest.raises(ValueError):
            trial.prompt(papers[case], "G")
    lock = trial.freeze(papers)
    assert lock["mapping"] == {
        "H01": {"F": "F"},
        "H02": {"F": "F"},
        "H03": {},
        "H04": {},
    }
    assert len(lock["order"]) == 4
    assert trial.schedule(lock["observations"]) == (lock["mapping"], lock["order"])


def test_unknown_bins_do_not_suppress_a_complete_window():
    data = paper()
    view = data["connections"]["healthy"]
    view["cartservice"].update(
        fast=0, slow=0, unknown=12, connect_median_ms=None, rtt_median_ms=None
    )
    assert trial.plan(data) == {"F": "F", "G": "G"}
    assert trial.prompt(data, "G") != trial.prompt(data, "F")


@pytest.mark.parametrize(
    "edit",
    [
        {"route": "private-label"},
        {"unknown": 12},
        {"fast": True},
        {"connect_median_ms": -1},
        {"rtt_median_ms": None},
        {"retransmitted": 1},
    ],
)
def test_reject_out_of_scope_fields_and_impossible_measurements(edit):
    data = paper()
    data["connections"]["incident"]["cartservice"].update(edit)
    with pytest.raises(ValueError):
        trial.prompt(data, "G")


def test_missing_endpoint_or_duplicate_probe_rejected():
    data = paper()
    del data["connections"]["healthy"]["cartservice"]
    with pytest.raises(ValueError):
        trial.plan(data)
    data = paper()
    data["probe"]["rows"].append(data["probe"]["rows"][0])
    with pytest.raises(ValueError):
        trial.prompt(data, "G")


def test_repeated_interleaved_schedule_and_independent_anonymous_grading():
    papers = {k: paper() for k in reversed(trial.CASES)}
    lock = trial.freeze(papers)
    stage = trial.revisions(papers)
    assert lock["revision_digest"] == trial.h.digest(stage.seal())
    assert stage.model == "gpt-6.2-sol" and stage.seal()["effort"] == "high"
    rng = Random(202612318)
    jobs = []
    for i in (1, 2):
        group = [[k, a, i] for k in trial.CASES for a in ("F", "G")]
        rng.shuffle(group)
        jobs.extend(group)
    assert len(jobs) == 16 and list(lock["order"].values()) == jobs
    answers = {(k, "original", 1): "原稿" for k in trial.CASES}
    answers.update({tuple(k): "复核稿" for k in jobs})
    grades = trial.grades(answers)
    assert grades.model == "gpt-6.3-astra" and grades.seal()["effort"] == "high"
    rng = Random(202612319)
    expected = [
        [*k, i] for i in (1, 2) for k in rng.sample(sorted(answers), len(answers))
    ]
    assert len(expected) == 40 and list(grades.jobs.values()) == expected
    for j, (case, arm, rep, _) in grades.jobs.items():
        prompt = grades.prompts[j]
        assert prompt == trial.p.grade_prompt(case, answers[case, arm, rep])
        assert trial.TCP_NOTE not in prompt and case not in prompt
    with pytest.raises(ValueError):
        trial.grade_order([("H01", "C", 1)])


def test_replay_failure_keeps_missing_copy_and_checks_freeze(monkeypatch, tmp_path):
    papers = {k: paper() for k in trial.CASES}
    papers["H01"]["access"]["leak"] = True
    papers["H02"]["connections"]["healthy"] = None
    lock = trial.freeze(papers)
    monkeypatch.setattr(trial.audit, "complete", lambda _: papers)
    calls = []

    def fake_session(stage, folder, *, run):
        calls.append((folder.name, run))
        failed = ("H03", "G", 2)
        rows = {n: {"issue": tuple(k) == failed} for n, k in stage.jobs.items()}
        raw = {
            tuple(k): {"report": "复核稿"}
            for k in stage.jobs.values()
            if tuple(k) != failed
        }
        return raw, rows

    monkeypatch.setattr(trial.s, "session", fake_session)
    data = trial.execute(tmp_path, lock)
    assert calls == [("reviews", False), ("grades", False)]
    assert len(data["reviews"]) == 10 and len(data["grades"]) == 24
    ids = {tuple(r["job"]) for r in data["labels"]}
    assert not any(k[0] == "H01" for k in ids)
    assert ("H02", "original", 1) in ids and ("H02", "G", 1) not in ids
    assert ("H03", "G", 1) in ids and ("H03", "G", 2) not in ids
    assert data["jobs"] == trial.grade_order(ids)
    papers["H03"]["answer"] = "封存后变化"
    with pytest.raises(ValueError):
        trial.review(tmp_path, lock)
    assert len(calls) == 2
