"""Only synthetic journals. A live worker must not spend against a replaced or shortened history."""

import json
from copy import deepcopy
from uuid import UUID

import pytest

from triage.batch_journal import Journal

PLAN = {"ids": ["A", "B"], "metrics": False, "shards": 2, "delays": {"A": 0.0, "B": 1.0}}


def _load(path):
    return json.loads(path.read_bytes())


def _save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def _snapshot(journal):
    return {p.name: p.read_bytes() for p in journal.directory.rglob("*.json")}


@pytest.fixture(params=["holmes_batch", "admission"])
def worker(request, tmp_path):
    j = Journal(tmp_path, family=request.param)
    j.directory.mkdir()
    assert j.configure(PLAN, [], 3, planned_repeats=3)
    return j


@pytest.mark.parametrize("value", [0, -1, True, False, 1.0, 1.25, "2"])
def test_invalid_limits_are_rejected_on_creation_resume_and_reservation(worker, value):
    new = Journal(worker.directory / "new")
    new.directory.mkdir(parents=True)
    with pytest.raises(SystemExit):
        new.configure(PLAN, [], value)
    assert not new.manifest.exists()
    original = _snapshot(worker)
    with pytest.raises(SystemExit):
        worker.configure(PLAN, [], value)
    assert _snapshot(worker) == original
    _save(worker.manifest, dict(_load(worker.manifest), max_starts=value))
    broken = _snapshot(worker)
    fresh = Journal(worker.directory.parent, family=worker.family)
    with pytest.raises(SystemExit):
        fresh.configure(PLAN, [], 5, planned_repeats=4)
    with pytest.raises(SystemExit):
        fresh.reserve(("B", 1), "cluster", False)
    assert _snapshot(worker) == broken


@pytest.mark.parametrize("case", ["metrics", "shards", "delays", "version", "ticket", "receipt", "both"])
def test_equality_between_bool_float_and_int_cannot_authorize_new_limits(worker, case):
    ticket = worker.reserve(("A", 1), "cluster", False)
    source = worker.starts / f"{ticket}.json"
    cfg = _load(worker.manifest)
    if case in ("metrics", "shards"):
        cfg["plan"][case] = 0 if case == "metrics" else 2.0
    elif case == "delays":
        cfg["plan"]["delays"]["A"] = False
    elif case == "version":
        cfg["version"] = 2.0
    else:
        if case in ("ticket", "both"):
            cfg["tickets"][ticket][1] = True
        if case in ("receipt", "both"):
            _save(source, dict(_load(source), repeat=True))
    _save(worker.manifest, cfg)
    broken = _snapshot(worker)
    fresh = Journal(worker.directory.parent, family=worker.family)
    with pytest.raises(SystemExit):
        fresh.configure(PLAN, [], 6, planned_repeats=5)
    assert _snapshot(worker) == broken


@pytest.mark.parametrize(
    "case", ["remove", "replace", "policy", "legacy", "cap", "no_cap", "repeats", "no_repeats", "reset"]
)
def test_recheck_prior_history_under_publish_lock_before_next_start(worker, case):
    ticket = worker.reserve(("A", 1), "worker-1", False)
    path = worker.starts / f"{ticket}.json"
    cfg = _load(worker.manifest)
    if case == "remove":
        del cfg["tickets"][ticket]
        path.unlink()
    elif case == "replace":
        cfg["tickets"][ticket][2] = "other"
        _save(path, dict(_load(path), cluster="other"))
    elif case == "policy":
        cfg["plan"]["metrics"] = True
    elif case == "legacy":
        cfg["legacy"]["fake"] = {}
    elif case == "cap":
        cfg["max_starts"] = 2
    elif case == "no_cap":
        cfg["max_starts"] = None
    elif case == "repeats":
        cfg["planned_repeats"] = 2
    elif case == "no_repeats":
        cfg.pop("planned_repeats")
    else:
        worker.manifest.unlink()
        path.unlink()
    if case != "reset":
        _save(worker.manifest, cfg)
    broken = _snapshot(worker)
    with worker.publishing(), pytest.raises(SystemExit):
        if case == "reset":
            worker.configure(PLAN, [], 5)
        else:
            worker.reserve(("B", 1), "worker-1", False)
    assert _snapshot(worker) == broken


def test_other_shard_can_raise_limit_extend_repeats_add_tickets_and_settle(worker):
    with worker.publishing():
        first = worker.reserve(("A", 1), "cluster-1", False)
    other = Journal(worker.directory.parent, family=worker.family)
    with other.publishing():
        assert other.configure(dict(reversed(list(PLAN.items()))), [], 4, planned_repeats=4)
        second = other.reserve(("B", 1), "cluster-2", False)
        other.finish(second, {"scenario": "B", "repeat": 1, "error": "pilot_exit", "exit": 1})
    with worker.publishing():
        worker.finish(first, {"scenario": "A", "repeat": 1, "error": "pilot_exit", "exit": 1})
        third = worker.reserve(("B", 2), "cluster-1", False)
    with other.publishing():
        fourth = other.reserve(("A", 2), "cluster-2", False)
    assert len({first, second, third, fourth}) == 4
    assert _load(worker.manifest)["planned_repeats"] == 4
    with worker.publishing(), pytest.raises(SystemExit, match="limit reached"):
        worker.reserve(("A", 3), "cluster-1", False)


def test_changed_mutable_input_does_not_rewrite_the_earlier_policy(worker):
    plan = deepcopy(PLAN)
    assert worker.configure(plan, [], None)
    plan["delays"]["A"] = 3.0
    cfg = _load(worker.manifest)
    cfg["plan"] = plan
    _save(worker.manifest, cfg)
    with pytest.raises(SystemExit):
        worker.reserve(("A", 1), "cluster", False)


def test_ticket_collision_never_replaces_a_receipt(worker, monkeypatch):
    monkeypatch.setattr("triage.batch_journal.uuid4", lambda: UUID(int=1, version=4))
    worker.reserve(("A", 1), "test", False)
    before = _snapshot(worker)
    with pytest.raises(SystemExit):
        worker.reserve(("B", 1), "test", False)
    assert _snapshot(worker) == before


@pytest.mark.parametrize("key", [None, (), ("A",), ("A", 1, 2), ("A", False), ("A", 1.0), ("A", 0), ("", 1)])
def test_only_well_formed_jobs_can_receive_tickets(worker, key):
    before = _snapshot(worker)
    with pytest.raises(SystemExit):
        worker.reserve(key, "test", False)
    assert _snapshot(worker) == before
