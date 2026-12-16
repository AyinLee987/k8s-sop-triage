"""Synthetic schedules with no third-party source file, environment credential or live dispatch."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from scripts import dispatch_order_controls as study
from triage import dispatch_draft, query_review


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_only_repaired_pair_changes_the_broken_arguments(kind):
    broken = study._fixture(kind, "different_broken")
    original = deepcopy(broken)
    repaired = study._fixture(kind, "different_repaired")
    assert broken == original and broken != repaired
    draft = dispatch_draft.prepare([broken], static_checks=True)
    assert draft.positions == (1, 2) and draft.message == repaired
    assert dispatch_draft.prepare([broken], projections_only=True).message is None
    for i, (left, right) in enumerate(zip(broken["tool_calls"], repaired["tool_calls"], strict=True)):
        assert left["id"] == right["id"] == study._IDS[i]
        assert query_review._object(left["function"]["arguments"]) is None
        params = query_review._object(right["function"]["arguments"])
        assert params == study.fixtures._params(kind, changed=bool(i))


@pytest.mark.parametrize("schedule", ["left_first", "right_first", "together"])
def test_order_constraints_need_no_timing_assumptions_or_thread_sleeps(schedule):
    order = study._Order(schedule)
    history = []

    def run(label):
        order.worker(label, history)
        order.backend(label, {"sample": label})
        return {"tool_call_id": label}

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = {key: pool.submit(run, key) for key in study._IDS}
        if order.delayed:
            first = next(k for k in study._IDS if k != order.delayed)
            history.append(jobs[first].result(timeout=5))
            assert order.delayed not in order.seen
            order.recorded.set()
            jobs[order.delayed].result(timeout=5)
            assert order.seen == {first: (), order.delayed: (first,)}
        else:
            for job in jobs.values():
                job.result(timeout=5)
            assert order.seen == {"left": (), "right": ()}
    assert set(order.entered) == set(study._IDS)


def _simulate(api, drive, kind, message, order):
    del api, drive
    calls = message["tool_calls"]
    if order.delayed == "left":
        calls = calls[::-1]
    history = []
    for request in calls:
        label = request["id"]
        args = query_review._object(request["function"]["arguments"]) or {}
        earlier = history if order.delayed else []
        order.seen[label] = tuple(c["tool_call_id"] for c in earlier)
        if earlier and earlier[0]["result"]["params"] == args:
            result = {"params": args, "status": "error", "error": "Refusing to run this tool call"}
        else:
            order.entered[label] = stored = study.fixtures._compact(args)
            result = {"params": stored, "status": "success", "data": "synthetic"}
        history.append({"tool_call_id": label, "result": result})
    return history


@pytest.mark.parametrize("kind", ["jq", "table"])
def test_wire_arguments_and_saved_objects_are_distinct_even_with_no_real_threads(monkeypatch, kind):
    monkeypatch.setattr(study, "_drive", _simulate)
    rows = [
        study._trial(None, None, kind, case, schedule)
        for case in study._EXPECTED
        for schedule in study._SCHEDULES
    ]
    assert len(rows) == 18
    assert [sum(row[k] for row in rows) for k in ("entered", "blocked", "empty_params")] == [31, 5, 4]


@pytest.mark.parametrize("fault", ["identity", "prior", "backend", "refusal", "params", "edited"])
def test_any_order_or_receipt_drift_invalidates_the_trial(monkeypatch, fault):
    def bad(api, drive, kind, message, order):
        history = _simulate(api, drive, kind, message, order)
        if fault == "identity":
            history[1]["tool_call_id"] = "left"
        elif fault == "prior":
            order.seen["right"] = ()
        elif fault == "backend":
            order.entered["right"] = {}
        elif fault == "refusal":
            history[1]["result"]["error"] = "another cause"
        elif fault == "params":
            history[0]["result"]["params"] = {}
        else:
            message["tool_calls"].reverse()
        return history

    monkeypatch.setattr(study, "_drive", bad)
    with pytest.raises(ValueError):
        study._trial(None, None, "table", "same_compact", "left_first")


def test_an_unrecognized_source_cannot_run_workers_or_write_output(monkeypatch, capsys, tmp_path):
    out = tmp_path / "private.json"
    monkeypatch.setattr(study, "_drive", lambda *_: pytest.fail("must not start"))
    with pytest.raises(SystemExit) as caught:
        study.main(["--source", str(tmp_path / "private-source"), "--out", str(out)])
    captured = capsys.readouterr()
    assert caught.value.code == 2 and not out.exists() and not captured.out and "private" not in captured.err
