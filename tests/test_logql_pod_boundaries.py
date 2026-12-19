"""Nanosecond identities and boundary derivations, without any external server."""

import json
from types import SimpleNamespace

import pytest

from monitoring.logql import pod_boundaries as probe
from triage.log_time import timestamp_ns


@pytest.mark.parametrize("phase", [0, 500000000])
def test_exact_origin_and_end(phase):
    origin = 2 * probe.NS + phase
    start = timestamp_ns(probe._iso(origin))
    data = probe._fixtures()
    for items in data.values():
        assert len({k for _, k, _ in items}) == len(items) < 50
        for offset, key, ms in items:
            at, line = probe._line(origin, offset, key, ms)
            row = json.loads(line)
            assert timestamp_ns(at) - start == offset
            assert row["timestamp"] == at and row["http.req.id"] == key and row["http.resp.took_ms"] == ms


@pytest.mark.parametrize("shift", [0, 500000000])
def test_interval_and_identity_have_distinct_checks(shift):
    cases = probe._fixtures()

    def choose(key):
        items = cases[key]
        tool = {k: ms for t, k, ms in items if 0 <= (t + shift) // probe.MS <= 720000}
        loki = {k: ms for t, k, ms in items if 0 < t <= probe.SPAN}
        return tool, loki

    tool, loki = choose("swap")
    assert probe._counts(tool) == probe._counts(loki)
    assert (tool != loki) == bool(shift)
    tool, loki = choose("flip")
    assert len(tool) == len(loki) == 20
    assert probe._counts(tool)["three"] == probe._counts(loki)["three"] == 2
    assert probe._counts(tool)["slow"] == 2 - bool(shift)
    assert probe._counts(loki)["slow"] == 2
    tool, loki = choose("edges")
    assert len(loki) == 7
    assert len(tool) == (7 if shift else 10)


@pytest.mark.parametrize("clock,value", [(23, 1), (22.5, 2), (22.499, 1)])
def test_duplicate_instant_or_wrong_evaluation_time_rejected(clock, value):
    server = SimpleNamespace(vector=lambda *_: [{"metric": {"pod": "p"}, "value": [clock, str(value)]}])
    with pytest.raises(ValueError):
        probe._read_members(server, 22500000000, {"p": []}, {"id1"})


def test_synthetic_query_preserves_every_label_and_window():
    observed = []

    def vector(expr, stamp):
        observed.append(expr)
        return [{"metric": {"pod": "p"}, "value": [22.5, "1"]}]

    server = SimpleNamespace(vector=vector)
    assert probe._read_members(server, 22500000000, {"p": []}, {"id1"}) == {"p": {"id1"}}
    assert "[12m]" in observed[0] and "sum by (pod)" in observed[0]
    with pytest.raises(ValueError):
        probe._read_members(server, 22500000000, {"p": []}, {"id-1"})
    assert len(observed) == 1
