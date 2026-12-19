"""Clock offsets on bounded synthetic fixtures, without launching Loki."""

from types import SimpleNamespace

import pytest
from test_log_rotation_repro import _api

from monitoring.logql import pod_clock_shift as shift


@pytest.fixture(scope="module", params=[False, True], ids=["A", "B"])
def inputs(request):
    return request.param, shift.cart._snapshots(request.param, False)


def test_same_totals_can_hide_one_exchange_on_every_pod(inputs):
    swap, data = inputs
    base = shift._expected(shift._window(data, 0))
    assert sum(map(len, base.values())) == 454
    assert shift._expected(shift._window(data, 999_999_999)) == base
    edge = shift._expected(shift._window(data, 10**9))
    assert [k for k in base if base[k] != edge[k]] == ["frontend-m8z"]
    warped = shift._expected(shift._window(data, shift._DELAY))
    assert len(base) == len(warped) == 5
    for i, pod in enumerate(("m8z", "f3n", "q6k", "h9d", "r2x")):
        key = "frontend-" + pod
        assert base[key] - warped[key] == {f"synthetic-{1000 + i}"}
        assert warped[key] - base[key] == {f"synthetic-{721000 + i}"}
    exports = shift._exports(_api([]), data)
    assert {p: len(v) for p, v in exports.items()} == {"frontend-q6k": 85, "frontend-r2x": 79}
    assert all(base[p] == v for p, v in exports.items())
    assert sum(len(v & warped[p]) for p, v in exports.items()) == 162
    assert sum(r.ms >= 180 for r in shift._window(data, 0)["frontend-r2x"]) == 51 - int(swap)


def _vector(sets):
    return [
        {"metric": {"pod": pod, "http_req_id": rid}, "value": [123, "1"]}
        for pod, ids in sets.items()
        for rid in sorted(ids)
    ]


def test_must_check_request_identity_and_denominator(inputs, monkeypatch):
    _, data = inputs
    window = shift._window(data, 0)
    sets = shift._expected(window)
    pods = {}
    for key, snap in data.items():
        n, candidates, _, hits, slow = shift.cart.lab._counts(snap)
        pods["frontend-" + key] = {
            "total": n,
            "slow": slow,
            "three": candidates,
            "three_slow": hits,
            "over_five_percent": 20 * slow > n,
            "three_over_five_percent": 20 * hits > n,
        }
    monkeypatch.setattr(shift.native, "_read", lambda *_: {"unassigned": None, "pods": pods})
    vector = _vector(sets)
    server = SimpleNamespace(vector=lambda *_: vector)
    assert shift._observe(server, 123, data, 0) == (pods, sets)
    vector[:] = _vector(shift._expected(shift._window(data, shift._DELAY)))
    with pytest.raises(ValueError):
        shift._observe(server, 123, data, 0)
    vector[:] = _vector(sets)
    pods["frontend-r2x"].update(total=1020, three_over_five_percent=False, over_five_percent=False)
    with pytest.raises(ValueError):
        shift._observe(server, 123, data, 0)


@pytest.mark.parametrize("error", ["duplicate", "missing", "side_label", "pooled", "foreign"])
def test_closed_source_only(inputs, error):
    _, data = inputs
    vector = _vector(shift._expected(shift._window(data, 0)))
    if error == "duplicate":
        vector[1] = vector[0]
    elif error == "missing":
        vector.pop()
    elif error == "side_label":
        vector[0]["metric"]["side"] = "injected"
    elif error == "pooled":
        vector[0]["value"][1] = "2"
    else:
        vector[0]["metric"]["pod"] = "frontend-other"
    with pytest.raises(ValueError):
        shift._members(SimpleNamespace(vector=lambda *_: vector), 123)
