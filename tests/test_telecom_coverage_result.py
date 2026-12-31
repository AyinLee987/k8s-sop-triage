"""R412 uses all incident times, with no access to other days' observations."""

import pytest

from scripts import telecom_coverage_result as r


def sample():
    return [
        ["level", "reason", "component", "timestamp", "datetime"],
        ["pod", "cpu", "c1", "1", "2020-04-11 00:00:01"],
        ["service", "closed", "d3", "2", "2020-04-11 00:00:02"],
        ["node", "loss", "n1", "3", "2020-04-12 00:00:03"],
    ]


def test_earliest_day_and_component_link():
    rows = sample()
    cuts = {"a": 2000, "b": 1000}
    e, t = r.labels(cuts, iter(rows))
    assert e["a"]["component"] == "d3" and len(e) == 2
    assert t["node"] == {"loss": 1}
    with pytest.raises(ValueError):
        r.labels(cuts, iter(rows + [rows[1]]))
    rows += [
        ["pod", "cpu", "c1", "4", "2020-04-10 00:00:00"],
        ["service", "closed", "d3", "5", "2020-04-10 00:00:02"],
    ]
    with pytest.raises(ValueError):
        r.labels(cuts, iter(rows))


def test_frozen_coverage_if_present():
    if r.DIGEST is not None:
        packet = r.verified()
        assert packet["crosses_day_start"] == ["d01"]
        assert packet["score"]["passed"] == all(packet["score"]["gate"].values())
