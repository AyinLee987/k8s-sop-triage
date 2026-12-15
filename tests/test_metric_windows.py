"""No Kubernetes, production names, kubelet access or real credentials."""

import json
import sys

import pytest

from scripts import pod_metrics as metrics

POD = {"name": "demo-abc-01", "host": "192.0.2.1", "age_s": 90, "cpu_limit_m": 600, "mem_limit_mi": None}


def series(container, cpu, periods, hits, ts, cgroup=None):
    labels = f'namespace="boutique",pod="{POD["name"]}",container="{container}",id="{cgroup or container}"'
    return "".join(
        f"{key}{{{labels}}} {num} {ts}\n"
        for key, num in [(metrics.USAGE, cpu), (metrics.PERIODS, periods), (metrics.THROTTLED, hits)]
    )


def parse(text):
    return metrics.parse(text, "boutique")


def cells(a, b, pod=POD):
    row = metrics.table([pod], parse(a), parse(b), 15).splitlines()[2]
    return [s.strip() for s in row.strip("|").split("|")]


A = series("shop", 3, 150, 10, 100000) + series("logger", 2, 120, 30, 101000)
B = series("shop", 5, 250, 10, 110000) + series("logger", 3, 320, 70, 121000)


def test_container_rates_are_added_after_individual_intervals():
    # 2 CPU seconds / 10 s + 1 CPU second / 20 s. A single aggregate timestamp would report 150m.
    row = cells(A, B)
    assert row[2:6] == ["250", "600", "13%（40/300）", "14%"]
    assert "shop" not in str(row) and "logger" not in str(row)
    assert metrics.stale([POD], parse(A), parse(B)) == []
    assert "logger" not in json.dumps(parse(A))


@pytest.mark.parametrize(
    "bad",
    [
        series("shop", 1, 20, 1, 110000),
        series("shop", 9, 180, 15, 110000, "new"),
        series("shop", 5, 250, 20, 100000),
        series("shop", 5, 250, 20, 0),
        "",
    ],
)
def test_one_member_must_not_mask_counter_reset_replacement_missing_or_stale(bad):
    # The other member increased enough to mask a reset in naive aggregate differences.
    other = series("logger", 10, 820, 270, 121000)
    row = cells(A, bad + other)
    assert row[2] == "-" and row[4] == "-"


def test_missing_per_member_refresh_retries_even_if_pod_max_timestamp_increased():
    stale = series("shop", 3, 150, 10, 100000) + series("logger", 3, 320, 70, 121000)
    assert metrics.stale([POD], parse(A), parse(stale)) == [POD["name"]]


@pytest.mark.parametrize("bad", ["NaN", "+Inf", "-Inf", "-1", "not-a-number", "1e999"])
def test_bad_measurement_invalidates_aggregate_instead_of_summing_surviving_member(bad):
    second = series("shop", bad, 250, 10, 110000) + series("logger", 3, 320, 70, 121000)
    row = cells(A, second)
    assert row[2] == "-" and row[4] == "13%（40/300）"


def test_impossible_sample_pairs_are_not_evidence_of_throttling():
    # The aggregate looks possible, but the first container gained 120 hits in 100 periods.
    contradictory = series("shop", 5, 250, 130, 110000) + series("logger", 3, 320, 70, 121000)
    assert cells(A, contradictory)[4] == "-"
    duplicate = B + series("logger", 3, 320, 70, 121000)
    assert cells(A, duplicate)[2:6] == ["-", "600", "-", "-"]
    no_period = B.replace(" 250 110000", " 250 110001")
    assert cells(A, no_period)[4:6] == ["-", "-"]
    assert cells(A, B, {**POD, "limited": ["absent"], "containers": ["shop", "logger", "absent"]})[2:6] == [
        "-",
        "600",
        "-",
        "-",
    ]


def test_per_core_and_total_cannot_be_counted_twice():
    raw = series("shop", 1, 10, 2, 100000).splitlines()[0]
    per_core = "\n".join(raw.replace("}", f',cpu="cpu{i}"}}') for i in range(2))
    assert parse(per_core)[POD["name"]][metrics.USAGE] == (2, 100000)
    assert metrics.USAGE not in parse(per_core + "\n" + raw)[POD["name"]]


@pytest.mark.parametrize("condition", ["replaced", "wrong_node", "credential", "endpoint_error"])
def test_collection_is_bound_to_the_listed_pod_and_never_prints_sensitive_errors(
    tmp_path, monkeypatch, capsys, condition
):
    token = tmp_path / "stub"
    token.write_text(
        "fixture-private" if condition != "credential" else "fixture-private\nextra", encoding="utf8"
    )
    monkeypatch.setenv("METRICS_TOKEN_FILE", str(token))
    monkeypatch.setattr(metrics.time, "sleep", lambda *_: None)
    monkeypatch.setattr(sys, "argv", ["metrics"])
    old = {**POD, "uid": "a"}
    replacement = {**POD, "uid": "b" if condition == "replaced" else "a"}
    second = {"name": "other", "host": "192.0.2.2", "cpu_limit_m": 100, "mem_limit_mi": None}
    pops = iter([[old, second], [replacement, second]])
    monkeypatch.setattr(metrics, "list_pods", lambda _: next(pops))
    samples = iter([A, B])

    def fake(host, secret):
        if condition == "endpoint_error":
            raise PermissionError("do not echo " + secret)
        return next(samples) if host == POD["host"] else A

    monkeypatch.setattr(metrics, "scrape", fake)
    assert metrics.main() == int(condition in ("credential", "endpoint_error"))
    captured = capsys.readouterr()
    assert "fixture-private" not in (captured.out + captured.err)
    assert ("40/300" in captured.out) == (condition == "wrong_node")


def test_no_timestamp_cannot_prove_a_counter_refresh():
    first = series("shop", 1, 10, 1, 0)
    second = series("shop", 5, 20, 5, 0)
    assert cells(first, second)[2:6] == ["-", "600", "-", "25%"]
