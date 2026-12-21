"""Use only local raw samples. The native TSDB check lives in obi_rpc_loopback.py."""

import json
import subprocess
import sys
from itertools import product

import pytest

from scripts.obi_rpc_review import render
from triage import obi_rpc

AT = 1_800_000_000
GET = "hipstershop.ProductCatalogService/GetProduct"
START = AT - 36.125


def group(
    durations=(100, 101, 180, 250, 251),
    *,
    status="OK",
    deployment="frontend",
    pod="private",
    instance="private-host",
    method=GET,
    side="client",
):
    labels = {
        "k8s_deployment_name": deployment,
        "k8s_namespace_name": "boutique",
        "rpc_system_name": "grpc",
        "k8s_pod_name": deployment + "-abc-" + pod,
        "rpc_method": method,
        "rpc_response_status_code": status,
        "instance": instance,
        "extra": "private-label",
    }
    rows = []
    for le, bound, prior in ((None, 100000, 8), ("+Inf", 100000, 8), ("0.1", 100, 2), ("0.25", 250, 6)):
        metric = {**labels, "__name__": f"rpc_{side}_call_duration_seconds_" + ("bucket" if le else "count")}
        if le:
            metric["le"] = le
        points = [
            [START, str(prior)],
            [START + 15, str(prior + sum(d <= bound for d in durations[:1]))],
            [START + 30, str(prior + sum(d <= bound for d in durations))],
        ]
        rows.append({"metric": metric, "values": points})
    return rows


def payload(series, **kwargs):
    return json.dumps(
        {"status": "success", "data": {"resultType": "matrix", "result": series}, **kwargs}
    ).encode()


def inspect(series):
    report = obi_rpc.inspect(payload(series), at=AT)
    assert "private" not in repr(report) + render(report)
    return report["rows"]


def test_bounds_bracket_all_threshold_placements():
    for times in product((0, 100, 101, 179, 180, 181, 250, 251), repeat=3):
        (row,) = inspect(group(times))
        assert (
            row["samples"] == 3
            and row["calls"] == 3
            and row["start_age_ms"] == 36125
            and row["end_age_ms"] == 6125
        )
        assert row["at_least_180ms_min"] == sum(t > 250 for t in times)
        assert row["at_least_180ms_max"] == sum(t > 100 for t in times)
        assert row["at_least_180ms_min"] <= sum(t >= 180 for t in times) <= row["at_least_180ms_max"]
    assert payload(group([110] * 7)) == payload(group([220] * 7))


def test_different_methods_collectors_and_status_are_independent():
    a, b, c, d, e, f = inspect(
        [
            *group(),
            *group(status="UNAVAILABLE"),
            *group(status="private-code"),
            *group(method="_OTHER"),
            *group(pod="other"),
            *group(side="server", deployment="productcatalogservice"),
        ]
    )
    assert [a["status"], b["status"], c["status"]] == ["ok", "non_ok", "unresolved"]
    assert d["method"] == "unresolved" and f["side"] == "server"
    assert e["sources"]["count"] == 17
    mixed = group()[:2] + group(instance="other")[2:]
    assert [r["state"] for r in inspect(mixed)] == ["missing", "missing"]
    assert [r["state"] for r in inspect(group()[:2] + group(pod="other")[2:])] == ["missing", "missing"]


@pytest.mark.parametrize(
    "damage,state",
    [
        ("drop", "missing"),
        ("single", "single"),
        ("different", "misaligned"),
        ("reset", "reset_or_conflict"),
        ("gap", "gap"),
        ("inf", "invalid_buckets"),
        ("order", "invalid_buckets"),
        ("inc", "reset_or_conflict"),
    ],
)
def test_no_numeric_claim_for_damaged_or_short_series(damage, state):
    rows = group()
    if damage == "drop":
        rows.pop()
    elif damage == "single":
        for line in rows:
            line["values"] = line["values"][:1]
    elif damage == "different":
        rows[2]["values"][1][0] -= 0.001
    elif damage == "reset":
        for line in rows:
            line["values"][1][1] = "0"
    elif damage == "gap":
        for line in rows:
            line["values"][0][0] -= 10
    elif damage == "inf":
        rows[1]["values"][2][1] = "12"
    elif damage == "order":
        rows[3]["values"][2][1] = "2"
    elif damage == "inc":
        rows[2]["values"][2][1] = "7"  # low bin rises faster than low+middle
    bad, good = inspect([*rows, *group(instance="second")])
    assert bad["state"] == state and "calls" not in bad
    assert good["state"] == "observed" and good["calls"] == 5


def test_zero_and_absent_series_do_not_certify_health():
    (row,) = inspect(group([]))
    assert row["state"] == "idle" and row["calls"] == 0
    for rows in (group([]), []):
        assert "不能证明健康" in render(obi_rpc.inspect(payload(rows), at=AT))


@pytest.mark.parametrize(
    "value", ["1.2", "-1", "1e777", "NaN", "1 ", " 1", "inf", "+Inf", 100, True, "9007199254740992"]
)
def test_samples_must_be_exact_nonnegative_integers(value):
    rows = group()
    rows[0]["values"][1][1] = value
    with pytest.raises(ValueError):
        inspect(rows)


@pytest.mark.parametrize("stamp", [AT - 120, AT + 1, START + 15, START + 25, True, "1", AT - 0.0001])
def test_no_aliasing_between_scrapes_and_no_out_of_scope_points(stamp):
    rows = group()
    rows[0]["values"][0][0] = stamp
    with pytest.raises(ValueError):
        inspect(rows)


@pytest.mark.parametrize(
    "damage",
    [
        {"rpc_system_name": "http"},
        {"rpc_method": "GetProduct"},
        {"k8s_pod_name": "obi-ab-cd"},
        {"k8s_namespace_name": "other"},
        {"k8s_deployment_name": "unknown"},
        {"__name__": "rate"},
        {"le": "0.1"},
        {"rpc_response_status_code": False},
    ],
)
def test_reject_mixed_or_unnamed_series(damage):
    rows = group()
    rows[0]["metric"].update(damage)
    with pytest.raises(ValueError):
        inspect(rows)


@pytest.mark.parametrize(
    "data",
    [
        b'{"status":"success","status":"success","data":{}}',
        payload(group(), warnings=["private"]),
        payload(group() + group()),
        payload(group(), status="error"),
        payload(group()).replace(b'"matrix"', b'"vector"'),
        b"{}",
        b"\xff",
    ],
)
def test_bad_response(data):
    with pytest.raises(ValueError):
        obi_rpc.inspect(data, at=AT)


def command(*args, data=b""):
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", "-I", "-S", "scripts/obi_rpc_review.py", *args],
        input=data,
        capture_output=True,
        timeout=10,
        check=False,
    )


def test_cli(tmp_path):
    assert command("--query").stdout.decode().strip() == obi_rpc.QUERY
    path = tmp_path / "test.json"
    data = payload(group())
    path.write_bytes(data)
    expected = obi_rpc.inspect(data, at=AT)
    r = command("--file", str(path), "--at", str(AT), "--json")
    assert r.returncode == 0 and json.loads(r.stdout) == expected
    r = command("--stdin", "--at", str(AT), data=data)
    assert r.returncode == 0 and r.stdout.decode().splitlines() == render(expected).splitlines()
    for argv in (["--stdin"], ["--stdin", "--at", str(AT)], ["--query", "--at", str(AT)]):
        result = command(*argv, data=b"private")
        assert result.returncode and not result.stdout and b"private" not in result.stderr
