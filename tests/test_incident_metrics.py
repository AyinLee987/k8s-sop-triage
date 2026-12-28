"""Entirely synthetic incident inputs. No cluster, archive, or model required."""

import json

import pytest

from scripts import incident_metrics as inc

NS = "isolated-98a4"
LIST = ("get", "pods", "-n", NS, "-o", "json")


def pod(app):
    names = ["server", "side"] if app == "currencyservice" else ["server"]
    return {
        "metadata": {
            "name": app + "-abc123-456",
            "uid": "private-" + app,
            "namespace": NS,
        },
        "spec": {
            "nodeName": inc.NODE,
            "containers": [
                {
                    "name": n,
                    "resources": {"limits": {"memory": "64Mi", "cpu": "100m"}},
                    "env": [{"name": "RELEASE_TAG", "value": "private-tag"}],
                }
                for n in names
            ],
        },
        "status": {
            "phase": "Running",
            "startTime": "2026-12-20T03:02:01Z",
            "containerStatuses": [
                {
                    "name": n,
                    "ready": True,
                    "containerID": "cid-" + app + n,
                    "restartCount": 0,
                    "state": {"running": {}},
                }
                for n in names
            ],
        },
    }


def fixtures():
    return [pod(app) for app in sorted(inc.boutique.SERVICES)]


def scrape(items, second=False):
    lines = []
    for item in items:
        p = item["metadata"]["name"]
        for c in item["spec"]["containers"]:
            label = (
                f'namespace="{NS}",pod="{p}",container="{c["name"]}",id="/{c["name"]}"'
            )
            for metric, x, y in [
                (inc.pm.USAGE, 1, 2.1),
                (inc.pm.PERIODS, 100, 320),
                (inc.pm.THROTTLED, 2, 24),
                (inc.pm.MEMORY, 4194304, 8388608),
            ]:
                lines.append(
                    f"{metric}{{{label}}} {y if second else x} {1730000000000 + 22000 * int(second)}"
                )
    lines.append(
        'container_cpu_usage_seconds_total{namespace="boutique",pod="private",container="server"} 52 1'
    )
    return "\n".join(lines)


def run(monkeypatch, *, before=None, after=None, first=None, last=None):
    sample = fixtures()
    queue = iter(
        [
            (LIST, json.dumps({"items": sample if before is None else before})),
            (inc.SCRAPE, scrape(sample) if first is None else first),
            (("pause", 22), None),
            (inc.SCRAPE, scrape(sample, True) if last is None else last),
            (LIST, json.dumps({"items": sample if after is None else after})),
        ]
    )

    def fake(*args):
        op, result = next(queue)
        assert args == op
        return result

    monkeypatch.setattr(inc.time, "sleep", lambda n: fake("pause", n))
    clock = iter([1111.0, 1133.0])
    monkeypatch.setattr(inc.time, "monotonic", lambda: next(clock))
    result = inc.metrics(NS, fake)
    assert not list(queue)
    return result


def test_same_containers_and_one_table(monkeypatch):
    table = run(monkeypatch, after=list(reversed(fixtures())))
    assert table.count("| ") >= 15 and table.count("-abc123-456") == 15
    assert "采集等待合计约 22 秒" in table
    assert "private" not in table
    assert "RELEASE_TAG" not in table
    row = next(
        line for line in table.splitlines() if line.startswith("| currencyservice")
    )
    assert "| 100 | 200 | 10%（44/440）" in row
    assert "16 / 128" in row


@pytest.mark.parametrize(
    "error",
    [
        "missing",
        "duplicate",
        "other",
        "restart",
        "cid",
        "uid",
        "terminating",
        "unready",
        "container",
        "node",
        "scope",
        "empty",
        "partial",
    ],
)
def test_ambiguous_inventory_refused(monkeypatch, error):
    items = fixtures()
    member = items[0]
    identity = member["status"]["containerStatuses"][0]
    bad = {}
    if error == "missing":
        items.pop()
    elif error == "duplicate":
        items.append(member)
    elif error == "other":
        items[0] = pod("other")
    elif error == "restart":
        identity["restartCount"] += 1
    elif error == "cid":
        identity["containerID"] = "other"
    elif error == "uid":
        member["metadata"]["uid"] = "replacement"
    elif error == "terminating":
        member["metadata"]["deletionTimestamp"] = "gone"
    elif error == "unready":
        identity["ready"] = False
    elif error == "container":
        member["status"]["containerStatuses"] = []
    elif error == "node":
        member["spec"]["nodeName"] = "bad-node"
    elif error == "scope":
        member["metadata"]["namespace"] = "another"
    elif error == "empty":
        bad["first"] = "no samples"
    elif error == "partial":
        bad["last"] = scrape(items[:-1], True)
    with pytest.raises(ValueError):
        run(monkeypatch, after=items, **bad)


def event(key, status=200, latency=11, path="/cart/checkout"):
    return json.dumps(
        {
            "message": "request complete",
            "http.req.id": key,
            "session": "private-session",
            "http.req.path": path,
            "http.req.method": "POST" if path == "/cart/checkout" else "GET",
            "http.resp.status": status,
            "http.resp.took_ms": latency,
            "message_extra": "private-account",
        }
    )


def test_v4_window_preserves_counts_and_omits_raw_fields():
    frontend = "\n".join(
        (
            event("a"),
            event("a"),
            event("b", 500, 183),
            event("c", 200, 10, "/"),
            event("health", 502, 1000, "/_healthz"),
        )
    )
    obs = inc.observation(frontend, 165)
    assert obs["duplicate_requests"] == 1 and obs["excluded_health_lines"] == 1
    assert obs["checkout_attempts"] == 2 and obs["checkout_failed"] == 1
    assert (
        obs["requests"] == 3 and obs["slow_180ms"] == 1 and obs["checkout_p50_ms"] == 97
    )
    symptom = "有用户反馈下单失败。"
    result = inc.ticket(NS, symptom, frontend, 165, "test table")
    assert (
        result
        == inc.build_prompt({"symptom": symptom}, NS, "prod", obs, "v4")
        + "\n\n以下是本次实时测得的 Pod 汇总指标。\ntest table"
    )
    assert "165 秒" in result and "下单 2 次，失败 1 次" in result
    assert "private" not in result and "http.req.id" not in result


@pytest.mark.parametrize(
    "frontend",
    [
        "",
        event("same") + "\n" + event("same", 500),
        "request complete",
        event("probe", path="/_healthz"),
    ],
)
def test_unreliable_window(frontend):
    with pytest.raises(ValueError):
        inc.observation(frontend, 165)


@pytest.mark.parametrize("elapsed", [0, -1, True, 150.0])
def test_elapsed_integer(elapsed):
    with pytest.raises(ValueError):
        inc.observation(event("a"), elapsed)


@pytest.mark.parametrize(
    "ns,symptom,table",
    [
        ("--bad", "symptom", "table"),
        ("a-fl05-2", "symptom", "table"),
        (NS, "FL05", "table"),
        (NS, "two\nlines", "table"),
        (NS, "answer", "table"),
        (NS, "symptom", "RELEASE_TAG"),
        (NS, "symptom", ""),
        (NS, "PAYMENT_SERVICE_ADDR", "table"),
    ],
)
def test_no_case_metadata(ns, symptom, table):
    with pytest.raises(ValueError):
        inc.ticket(ns, symptom, event("a"), 150, table)
