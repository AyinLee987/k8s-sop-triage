"""Deterministic offline projections. Use the CLI to rerun the native SDK."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
import test_recommendation_wait

from experiments.business import recommendation_trace as probe

source_fixture = test_recommendation_wait.source


def _fixture(name):
    clock = 0
    records = []

    def rpc(method, length=2, failure=False):
        nonlocal clock
        records.append(
            {
                "method": "hipstershop." + method,
                "start_ms": clock,
                "end_ms": clock + length,
                "code": 14 if failure else 0,
            }
        )
        clock += length

    get = "ProductCatalogService/GetProduct"
    rpc(get, 1002 if name == "primary" else 2)
    rpc("CurrencyService/GetSupportedCurrencies")
    rpc("CartService/GetCart")
    rpc("CurrencyService/Convert")
    rpc(
        "RecommendationService/ListRecommendations",
        1002 if name.startswith("list") else 2,
        name == "list_error",
    )
    if name != "list_error":
        for i in range(5):
            wait = 200 if name == "details" else 0
            if i == 4 and name.startswith("last"):
                wait = 1000
            if i == 4 and name == "before_last":
                clock += 1000
            rpc(get, 2 + wait, i == 4 and name == "last_error")
    rpc("AdService/GetAds")
    failed = name.endswith("_error")
    return {
        "case": name,
        "total_ms": clock + (1000 if name == "write" else 0),
        "cards": 0 if failed else 4,
        "response_bytes": 200 if failed else 500,
        "http": 200,
        "calls": records[::-1],
    }


@pytest.fixture
def rows():
    names = "control list last_error before_last primary details write list_error last"
    return [_fixture(name) for name in names.split()]


def test_partial_observation_is_not_a_diagnosis(rows):
    intact = deepcopy(rows)
    output = probe.compare(rows)
    assert probe.compare(rows[::-1]) == output
    assert rows == intact
    seen = output["cases"]
    assert output["observed_calls"] == 94
    assert seen["last_error"]["seen_error"] == "detail"
    assert seen["list_error"]["seen_error"] == "list"
    assert seen["primary"]["seen_detail_ms"] == [2] * 5
    assert seen["before_last"]["uncovered_ranges_ms"] == [[18, 1018]]
    assert seen["write"]["uncovered_ranges_ms"] == [[22, 1022]]
    assert output["without_fifth_detail"] == {
        "total_ms": 1022,
        "primary_ms": 2,
        "list_ms": 2,
        "seen_detail_ms": [2] * 4,
        "other_rpc_ms": 8,
        "uncovered_ms": 1002,
        "uncovered_ranges_ms": [[18, 1020]],
        "seen_error": None,
    }


def test_report_multiple_gaps_without_moving_them_into_detail_time():
    calls = _fixture("control")["calls"]
    calls[-1]["start_ms"] = 1
    calls[1]["end_ms"] -= 1
    read = probe.measure(30, calls)
    assert read["uncovered_ms"] == 10
    assert read["uncovered_ranges_ms"] == [[0, 1], [19, 20], [22, 30]]
    assert sum(read["seen_detail_ms"]) == 9


@pytest.mark.parametrize(
    "bad",
    [
        {"code": -1},
        {"code": 17},
        {"code": False},
        {"code": 0.5},
        {"code": "OK"},
        {"code": 14},
        {"end_ms": 20},
        {"end_ms": 0},
        {"start_ms": -1},
        {"end_ms": True},
        {"start_ms": 1.5},
        {"method": "other/GetProduct"},
        {"untrusted": "value"},
    ],
)
def test_invalid_call_or_failure_followed_by_more_details(bad):
    calls = _fixture("control")["calls"]
    calls[-1].update(bad)
    with pytest.raises(ValueError):
        probe.measure(22, calls)


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4, 10])
def test_require_recognizable_route(index):
    calls = _fixture("control")["calls"][::-1]
    del calls[index]
    with pytest.raises(ValueError):
        probe.measure(22, calls)


@pytest.mark.parametrize(
    "bad", ["extra", "repeat", "missing", "wrong_card", "status", "time", "fail", "length", "equal_gap"]
)
def test_trial_fails_closed(rows, bad):
    row = rows[-1]
    if bad == "extra":
        row["pod"] = "private"
    if bad == "repeat":
        row["case"] = "control"
    if bad == "missing":
        rows.pop()
    if bad == "wrong_card":
        row["cards"] = 0
    if bad == "status":
        row["http"] = 500
    if bad == "time":
        row["total_ms"] -= 1
    if bad == "fail":
        rows[2]["calls"][1]["code"] = 0
    if bad == "length":
        row["response_bytes"] += 1
    if bad == "equal_gap":
        rows[3]["calls"][1].update(start_ms=1000, end_ms=1002)
    with pytest.raises(ValueError):
        probe.compare(rows)


def test_launch_uses_the_existing_offline_harness(monkeypatch, source_fixture, rows):
    def fake(cmd, *, cwd, env, **kwargs):
        name = "TestRecommendationTrace"
        assert env["GOPROXY"] == "off" and f"-run=^{name}$" in cmd
        mapping = json.loads((cwd.parents[1] / "overlay.json").read_bytes())
        assert len(mapping["Replace"]) == 3
        assert any(
            path.endswith(("/recommendation_trace_test.go", "\\recommendation_trace_test.go"))
            for path in mapping["Replace"]
        )
        data = "RECOMMENDATION_TRACE " + json.dumps(rows) + "\n"
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(
                [
                    json.dumps({"Test": name, "Action": "output", "Output": data}),
                    json.dumps({"Test": name, "Action": "pass"}),
                ]
            ).encode(),
        )

    monkeypatch.setattr(probe.recommendation_wait.subprocess, "run", fake)
    assert probe.run(source_fixture) == probe.compare(rows)
