"""The common source is given only by a collector register, never inferred from totals."""

import json
from dataclasses import replace

import pytest
from test_log_rotation_repro import _api
from test_route_counts import GET, POD, POST, success

from scripts import cart_source_trial as trial


@pytest.mark.parametrize("key", trial.CASES)
def test_each_different_file_has_two_indistinguishable_decisions(key):
    end, *specs = trial.CASES[key]
    assert sorted(trial.ORDERS[key]) == [(0, "path"), (0, "post"), (1, "path"), (1, "post")]
    for i, spec in enumerate(specs):
        calls = []
        pages, outcomes = trial._pair(_api(calls), spec, end)
        assert [op for pos, op in trial.ORDERS[key] if pos == i] == ["post", "path"]
        assert [pages[name][0] for name in ("post", "path")] == [spec.post_id, spec.path_id]
        assert all(
            params["pod_name"] == spec.pod and wire.startswith(f"[{spec.pod}/") for params, wire in calls
        )
        if spec.path_id == spec.post_id:
            assert len(calls) == 2 and calls[0][1] == calls[1][1]
            assert outcomes == [spec.get]
        else:
            assert len(calls) == 4 and outcomes[0] < 90 <= outcomes[1]
            for index, loss in ((0, 1), (2, spec.post + 1)):
                early, late = [r[1].splitlines() for r in calls[index : index + 2]]
                assert early[loss:] == late[:-loss]
                assert all("diagnostic" in row for row in late[-loss:])


def test_any_change_even_outside_body_or_a_source_alias_aborts(monkeypatch):
    end, left, right = trial.CASES["A"]

    def corrupt(result, n):
        if n == 4:
            result.extra = "different receipt"

    with pytest.raises(ValueError, match="distinguish"):
        trial._pair(_api([], corrupt), right, end)
    monkeypatch.setitem(trial.CASES, "A", (end, left, replace(right, post_id=left.post_id)))
    with pytest.raises(ValueError, match="register"):
        trial.build(None, "A")


def _readings():
    for serial, pod, label in (
        ("Y73", "frontend-k8f", POST),
        ("R14", "frontend-p2m", POST),
        ("Y73", "frontend-k8f", GET),
        ("L87", "frontend-p2m", GET),
    ):
        status, params, data = success(label, matched=30, available=22 if label == GET else 15)
        params["pod_name"] = pod
        yield serial, json.dumps({"status": status, "params": params, "data": data.replace(POD, pod)})


def test_author_gets_both_real_notes_only_at_review():
    first, second = trial._packet(_readings())
    assert first.count("采集登记号 Y73") == 2 and first.count("tool_call_metadata=") == 4
    assert trial.drift_prompt._CART not in first
    assert second.startswith(trial.RECHECK) and second.count(trial.drift_prompt._CART) == 2
    assert [i for i in ("#1", "#2", "#3", "#4") if i in second] == ["#1", "#2", "#3", "#4"]
    with pytest.raises(ValueError, match="both checks"):
        trial._packet(list(_readings())[:3])


def test_all_packets_verified_before_creation_and_never_replaced(monkeypatch, tmp_path):
    monkeypatch.setattr(trial.pinned, "_load", lambda path: None)
    monkeypatch.setattr(trial, "build", lambda api, key: ({"first": key, "checking": "复核"}, [[1], [2, 3]]))
    out = tmp_path / "packets"
    result = trial.reproduce(None, out)
    assert sorted(result) == ["A", "B", "C"]
    assert len(list(out.iterdir())) == 6
    assert (out / "A-checking.txt").read_bytes() == "复核\n".encode()
    with pytest.raises(FileExistsError):
        trial.reproduce(None, out)
