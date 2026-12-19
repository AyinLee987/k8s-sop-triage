"""Independent fixture checks for the single retained query export."""

import json
from collections import Counter

import pytest
from test_log_rotation_repro import _api

from scripts import log_budget_handoff as lab


def test_ticket_and_single_visible_change():
    calls = []
    tasks = lab.run(_api(calls))
    assert tasks["initial"].count("fetch_pod_logs") == 10
    assert (
        tasks["initial"].replace('"http.resp.took_ms":179,', '"http.resp.took_ms":180,', 1)
        == tasks["alternative"]
    )
    assert "上限" not in tasks["initial"] and "优先" not in tasks["initial"]
    assert [int(s.split()[0][1:]) for s in tasks["initial"].splitlines() if s.startswith("#")] == list(
        lab._ARRIVAL
    )
    assert sorted(lab._ARRIVAL) == list(range(1, 11))
    assert all(p["limit"] == 1 for p, _ in calls[:10])
    assert Counter(wire for _, wire in calls[:10]).most_common()[0][1] == 2
    for key in lab._CASES:
        pages = [w for p, w in calls[:10] if p["pod_name"] == "frontend-" + key]
        assert len(pages) == 2 and pages[0] == pages[1]
        assert (
            len({json.loads(line.split(" ", 2)[2])["http.req.id"] for line in pages[0].splitlines()[:-1]})
            == len(pages[0].splitlines()) - 1
        )


@pytest.mark.parametrize(
    "key,variant,before,after",
    [("q6k", "within", 179, 180), ("q6k", "outside", 12, 1000), ("f3n", "edge", 179, 180)],
)
def test_counterfactual_changes_one_duration_only(key, variant, before, after):
    first = lab._make(key).wire.splitlines()
    other = lab._make(key, variant).wire.splitlines()
    [(a, b)] = [(a, b) for a, b in zip(first, other, strict=True) if a != b]
    assert a.replace(f'"http.resp.took_ms":{before},', f'"http.resp.took_ms":{after},') == b


def test_possible_and_actual_decisions_are_separate():
    inputs = {key: lab._counts(lab._make(key)) for key in lab._CASES}
    ok = {}
    for key, (total, size, last, _, _) in inputs.items():
        # Enumerate how many of the other candidates could be slow.
        ways = [i for i in range(size) if i + int(last >= 180) >= total // 20 + 1]
        if ways and size <= 100:
            ok[key] = size
    assert ok == {"q6k": 85, "r2x": 79}
    assert inputs["q6k"] == (1679, 85, 179, 83, 83)
    assert lab._counts(lab._make("q6k", "within")) == (1679, 85, 179, 84, 84)
    assert lab._counts(lab._make("q6k", "outside")) == (1679, 85, 179, 83, 84)


@pytest.mark.parametrize("limit", [False, 0, -1, "1", 1.0])
def test_invalid_limits_rejected_before_read(limit):
    with pytest.raises(ValueError):
        lab.source._query(None, None, "post", limit=limit)


def test_partial_replay_with_misleading_footer_is_rejected():
    def truncate(result, _):
        result.data = result.data.split("\n", 1)[1]

    with pytest.raises(ValueError):
        lab._read(_api([], truncate), "q6k", lab._make("q6k"), True, 85)
