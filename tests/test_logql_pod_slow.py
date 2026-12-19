"""Query structure and sparse-vector semantics. Native fixtures are in pod_slow_repro."""

import json
import sys
from types import SimpleNamespace

import pytest

from monitoring.logql import check
from monitoring.logql import pod_slow as pod
from monitoring.logql import pod_slow_repro as repro
from monitoring.logql.local_loki import Local, QueryError


def test_alert_uses_same_filter_and_counts_without_request_ids():
    queries = pod.expressions("alert")
    assert set(queries) == {"slow", "total", "unassigned_total", "unassigned_slow", "ratio"}
    for name, original in zip(("slow", "total"), pod._split(check.expressions()[check.SLOW]), strict=True):
        text = queries[name]
        assert text.startswith("sum by (pod) (") and 'pod!=""' in text.split("|")[0]
        assert (
            text.replace("sum by (pod) (", "sum(").replace(', pod!=""', "").replace(" | keep pod", "")
            == original
        )
        absent = queries["unassigned_" + name]
        assert 'pod=""' in absent.split("|")[0] and "by (pod)" not in absent
        assert absent.replace(', pod=""', "").replace(" | keep namespace", "") == original
    assert all("http_req_id" not in e for e in queries.values())
    assert queries["ratio"].count(" [2m]") == 3


def test_add_to_cart_cannot_inherit_the_alert_interval_or_count_a_get():
    queries = pod.expressions("cart")
    for kind, text in queries.items():
        assert "[2m]" not in text and "[12m]" in text
        assert text.count('| http_req_method="POST" | http_req_path="/cart"') == text.count("[12m]")
        assert (pod._THREE in text) == ("three" in kind)
    with pytest.raises(ValueError):
        pod.expressions("get")


@pytest.mark.parametrize("fragment", ["| json", "[2m]", "> 0.05", "sum(", "| http_resp_took_ms >= 180"])
def test_do_not_guess_new_filter_shapes(fragment):
    with pytest.raises(ValueError):
        pod._split(check.expressions()[check.SLOW].replace(fragment, "changed", 1))


def test_zero_is_supported_only_when_valid_denominator_present():
    assert pod.summarize({"total": {}, "slow": {}}) == {}
    result = pod.summarize({"total": {"a": 20, "b": 1, "c": 19}, "slow": {"a": 1, "c": 1}})
    assert result["b"] == {"slow": 0, "total": 1, "over_five_percent": False}
    assert not result["a"]["over_five_percent"] and result["c"]["over_five_percent"]
    assert pod.summarize({"total": {None: 1}, "slow": {None: 1}})[None]["slow"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"total": {"x": 1}},
        {"total": {"x": 1}, "slow": {"y": 1}},
        {"total": {"x": 1}, "slow": {"x": 2}},
        {"total": {"x": 0}, "slow": {}},
        {"total": {"x": False}, "slow": {}},
        {"total": {"x": 1}, "slow": {"x": True}},
        {"total": {"x": 10}, "slow": {"x": 6}, "three": {"x": 8}, "three_slow": {"x": 3}},
        {"total": {"x": 10}, "slow": {"x": 1}, "three": {"x": 3}, "three_slow": {"x": 2}},
    ],
)
def test_inconsistent_counts_raise(invalid):
    with pytest.raises(ValueError):
        pod.summarize(invalid)


def test_vectors_preserve_source_and_fail_loudly(monkeypatch):
    client = Local(None, None)
    reply = {
        "status": "success",
        "data": {"resultType": "vector", "result": [{"metric": {"pod": "west"}, "value": [7, "1"]}]},
    }
    monkeypatch.setattr(client, "http", lambda *_: (200, json.dumps(reply).encode()))
    assert client.query("query", 7_000_000_000) == [1.0]
    assert repro._vector(client, "query", 7_000_000_000) == {"west": 1}
    reply["data"]["result"] *= 2
    with pytest.raises(ValueError):
        repro._vector(client, "query", 7_000_000_000)
    reply["warnings"] = ["partial result"]
    with pytest.raises(QueryError):
        repro._vector(client, "query", 7_000_000_000)
    monkeypatch.setattr(client, "http", lambda *_: (400, b"series_limit"))
    with pytest.raises(QueryError):
        repro._read(client, 7_000_000_000, "cart")


@pytest.mark.parametrize(
    "labels,value",
    [
        ({"pod": ""}, 1),
        ({"pod": "east", "user": "1"}, 1),
        ({}, 1),
        ({"pod": "x"}, 0),
        ({"pod": "x"}, 1.25),
        ({"pod": "x"}, "NaN"),
    ],
)
def test_wrong_shape_or_count(labels, value):
    client = SimpleNamespace(vector=lambda *_: [{"metric": labels, "value": [123, str(value)]}])
    with pytest.raises(ValueError):
        repro._vector(client, "query", 123)


def test_print_does_not_invoke_loki(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["pod_slow", "--scope", "cart", "--query", "three_slow"])
    pod.main()
    assert capsys.readouterr().out.strip() == pod.expressions("cart")["three_slow"]


def test_preserve_whitespace_inside_shared_quoted_filters():
    expr = check.expressions()[check.SLOW].replace("request complete", "request  complete")
    slow, total = pod._split(expr)
    assert all(part.count("request  complete") == 2 for part in (slow, total))
