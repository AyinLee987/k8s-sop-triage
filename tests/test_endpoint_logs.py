"""Boundary tests for the archived logs, never the original answer key."""

import json

import pytest

from scripts import endpoint_input as subject
from scripts import endpoint_logs as log

POD = "frontend-123456789-aaaaa"
PARAMS = {"pod_name": POD, "namespace": "boutique", "limit": 10}
TS = "1970-01-01T00:02:10.000000001Z"


def table(lines, extra="", omitted=False):
    rule = "=" * 80
    n = len(lines)
    display = f"latest {n} of {n + 1} logs (1 omitted)" if omitted else f"all {n} logs"
    return "\n".join(
        [
            *lines,
            "",
            rule,
            "LOG QUERY METADATA",
            rule,
            f"- Pod: {POD}",
            "- Namespace: boutique",
            extra,
            f"Total logs found before filtering: {n + int(omitted)}",
            f"Display: Showing {display}",
            rule,
        ]
    )


def capture(raw):
    book = {}
    clean = log.inp.clean(raw, book)
    return log.page(PARAMS, raw, clean, book, 100, 131)


def end(**kw):
    return {
        "message": "request complete",
        "timestamp": TS,
        "http.resp.took_ms": 3,
        **kw,
    }


def failure(prefix="could not retrieve product: ", msg="request error"):
    return {
        "timestamp": TS,
        "message": msg,
        "error": prefix + "rpc error: code = Unavailable desc = dial tcp: i/o timeout",
    }


def test_skip_echoes_and_unrelated_rows():
    raw = table(
        [
            json.dumps(failure()),
            json.dumps(end()),
            json.dumps(end(app="other")),
            json.dumps({"error": "connection refused"}),
            "not an object",
        ],
        "- Filter: " + json.dumps(failure()),
        True,
    )
    page = capture(raw)
    assert page["rows"] == 5 and page["clipped"]
    assert page["hits"] == [
        {
            "kind": "timeout",
            "target": None,
            "via": "productcatalogservice",
            "visible": "whole",
            "age": "before",
        },
        {
            "kind": "latency",
            "target": None,
            "via": None,
            "visible": "whole",
            "age": "before",
        },
    ]
    with pytest.raises(ValueError):
        capture(raw.replace(POD, "cartservice"))


def test_sidecar_not_server():
    row = json.dumps(end())
    page = capture(
        table(
            [POD + "/proxy: " + row, POD + "/server: " + row], "- Containers: Multiple"
        )
    )
    assert page["multiple"] and len(page["hits"]) == 1


def test_recommended_detail_vs_list_or_nested_error():
    assert (
        log.wrapper(
            failure(
                "failed to get recommended product info (#X90): ",
                "failed to get product recommendations",
            )
        )
        == "productcatalogservice"
    )
    assert log.wrapper(failure("failed to get shipping quote: ")) == "shippingservice"
    assert (
        log.wrapper(
            failure(
                "failed to get shipping quote: failed to convert currency for shipping cost: "
            )
        )
        is None
    )
    assert log.wrapper(failure("could not retrieve cart: ")) == "cartservice"
    assert (
        log.wrapper(failure("failed to get ads: ", "failed to retrieve ads"))
        == "adservice"
    )
    assert log.wrapper(failure("failed to get ads: ")) is None
    assert log.wrapper(failure("checkoutservice: ")) is None


def test_check_target_and_duration_are_independent():
    obs = {
        "message": "synthetic check",
        "target": "frontend",
        "took_ms": 0,
        "status": "ConnectionError",
    }
    assert list(log.signals(obs, "uptime-checker")) == [
        ("connect", "frontend", None),
        ("latency", "frontend", None),
    ]
    obs.update(target="frontend slow", took_ms=True)
    assert list(log.signals(obs, "uptime-checker")) == [("connect", None, None)]
    assert not list(
        log.signals({"message": "sync cycle finished", "took_ms": 7}, "promo-feed-sync")
    )
    assert not list(log.signals(end(**{"http.resp.took_ms": -3}), "frontend"))
    assert not list(
        log.signals(
            {
                "message": "request error",
                "error": "rpc error: code = Canceled desc = waiting for connections",
            },
            "frontend",
        )
    )


def test_time_edges_without_guessing_incident_end():
    assert log.age(end(), 131, 140) == "older"
    assert log.age(end(), 130, 131) == "before"
    assert log.age(end(), 110, 130) == "after"
    assert log.age(end(timestamp="yesterday"), 110, 130) == "unknown"


def test_mask_truncation_and_no_cross_fragment_match():
    for sample, expected in ((end(note="password"), "masked"), (end(), "trimmed")):
        raw = table(["x " * 450, json.dumps(sample), "y " * 450])
        [hit] = capture(raw)["hits"]
        assert hit["visible"] == expected
    signal = ("connect", "frontend", None)
    target = '"target": "frontend", '
    status = '"status": "ConnectionError"'
    row = target + " " * 1900 + status
    assert log.exposure(row, 0, len(row), "uptime-checker", signal) == "trimmed"
    assert (
        log.exposure(
            target + status + " " * 1900, 0, len(row), "uptime-checker", signal
        )
        == "key"
    )
    assert not log.key('"http.resp.took_ms": 1', "frontend", "latency", None, None)


def test_observations_grouped_only_within_page():
    hit = {
        "kind": "timeout",
        "target": None,
        "via": None,
        "age": "older",
        "visible": "whole",
    }
    later = dict(hit, age="before")
    assert subject.compact([hit, later, hit], "logs") == [
        dict(hit, count=2),
        dict(later, count=1),
    ]
    assert log.owner(PARAMS) == "frontend"
    assert log.owner(dict(PARAMS, namespace="elsewhere")) is None
