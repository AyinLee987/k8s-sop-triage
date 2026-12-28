"""No cluster or Holmes installation needed for the attribution and boundary controls."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_frontend_reread import completion

from scripts import frontend_filter_trial as testbed


def test_net_zero_can_conceal_misallocation():
    rows = [("one", "POST", "/cart"), ("two", "GET", "/")]
    truth = {"one": ("POST /cart", 0), "two": ("GET /", 1)}
    result = testbed.measure([("GET /cart", 0), ("GET /", 1)], rows, {0, 1}, truth)
    assert result["missed"] == result["extra"] == 1 and result["net"] == 0
    assert result["causes"] == {"method": 1} and result["post_in_get"] == 1


def test_competing_reasons_do_not_double_count():
    rows = [
        ("one", "POST", "/cart"),
        ("two", "GET", "/cart?x=1"),
        ("probe", "GET", "/"),
        None,
    ]
    truth = {"one": ("POST /cart", 0), "two": ("other", 0)}
    hits = [("POST /cart", 0)] * 2 + [
        ("GET /cart", 0),
        ("GET /cart", 1),
        ("GET /", 2),
        ("GET /", 3),
    ]
    r = testbed.measure(hits, rows, {0, 1, 2, 3}, truth)
    assert r["extra"] == 5 and r["repeated_core_ids"] == 2
    assert r["causes"] == {
        "duplicate": 1,
        "method": 1,
        "nonuser": 1,
        "not_completion": 1,
        "path": 1,
    }
    assert testbed.measure(hits, rows, set(), truth)["causes"] == {"outside": 6}
    assert testbed.route("GET", "/product") == "other"
    assert testbed.route("GET", "/product/0123456789") == "GET /product"


class Params(SimpleNamespace):
    limit = None

    def model_copy(self, *, update):
        return Params(**{**vars(self), **update})


def simulate(_, text):
    logs = []
    for line in text.splitlines():
        ns, body = testbed.source.split(line.partition("] ")[-1])
        logs.append(SimpleNamespace(content=body, timestamp_ms=ns // 1_000_000))
    return SimpleNamespace(logs=logs)


def filter_lines(logs, p):
    a, b = [
        testbed.source.split(x + " _")[0] // 1_000_000
        for x in (p.start_time, p.end_time)
    ]
    hits = [log for log in logs if re.search(p.filter, log.content, re.IGNORECASE)]
    kept = [log for log in hits if a <= log.timestamp_ms <= b]
    return (
        kept[-p.limit :] if p.limit else kept,
        len(kept),
        False,
        False,
        len(logs) - len(hits),
        0,
    )


@pytest.mark.parametrize("ordered", [True, False])
def test_factorial_and_lower_boundary(ordered):
    end = 1767225765
    lines = []
    for k, (offset, method, ms) in enumerate(
        [
            (-180, "POST", 1),
            (-165, "GET", 5),
            (-30, "POST", 1000),
            (-11, "GET", 100),
            (0, "GET", 180),
        ]
    ):
        r = json.loads(completion(f"private-{k}", duration=ms))
        del r["http.req.path"]
        r.update(
            {"http.req.method": method, "http.req.path": "/cart", "http.resp.bytes": 5}
        )
        lines.append(
            (
                (end + offset) * testbed.S,
                testbed.source.stamp(end + offset)
                + " "
                + json.dumps(r, separators=(",", ":"), sort_keys=ordered),
            )
        )
    api = SimpleNamespace(
        _parse_kubectl_logs=simulate,
        filter_logs=filter_lines,
        FetchPodLogsParams=Params,
    )
    result = testbed.evaluate(api, "private", lines, end)
    assert "private" not in str(result)
    assert result["routes"]["GET /cart"] == [2, 2, 1, 0]
    assert result["routes"]["POST /cart"] == [1, 1, 1, 1]
    assert result["structured"]["net"] == 0
    cases = result["modes"]
    if not ordered:
        assert cases["after_get"]["missed"] == 3
        assert cases["after_get"]["three_digits"] == 0
        return
    assert result["boundary"]["limited"] == 1
    assert cases["before"]["n"] == 7 and cases["before_get"]["n"] == 5
    assert cases["after"]["n"] == 5 and cases["after_get"]["n"] == 4
    assert cases["after_get"]["three_digits"] == 2
    assert cases["after"]["causes"] == {"outside": 1, "method": 1}


@pytest.mark.parametrize("reason", ["uid", "restarted", "replicas", "coverage"])
def test_no_extra_read_on_rejected_sampling(monkeypatch, reason):
    original = {"one": ("uid", "container", 0)}
    after = (
        {"one": ("other", "container", 0)}
        if reason == "uid"
        else {"one": ("uid", "container", 1)}
    )
    if reason == "replicas":
        original["two"] = ("uid2", "container2", 0)
    snapshots = iter([original, original if reason == "coverage" else after])
    monkeypatch.setattr(testbed.source, "snapshot", lambda _: next(snapshots))
    calls = []

    def run(*args):
        calls.append(args)
        return "2026-12-01T00:00:00Z x"

    with pytest.raises(ValueError):
        testbed.trial(None, run)
    assert len(calls) == int(reason != "replicas")


def test_archived_window_totals():
    path = Path(__file__).resolve().parents[1] / "docs" / "FRONTEND_FILTERS.json"
    records = json.loads(path.read_text("utf8"))
    assert len(records) == 3
    for r in records:
        expected = sum(r["routes"][k][0] for k in testbed.LABELS)
        for q in [*r["modes"].values(), r["structured"]]:
            assert q["n"] - expected == q["net"] == q["extra"] - q["missed"]
            assert sum(q["causes"].values()) == q["extra"]
        assert r["modes"]["after"]["post_in_get"] == r["routes"]["POST /cart"][0]
        assert r["modes"]["after_get"]["causes"] == r["structured"]["causes"]
