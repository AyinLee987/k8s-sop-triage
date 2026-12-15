"""Exercise the monitor with synthetic client events and frontend requests only."""

import json
from contextlib import nullcontext
from copy import deepcopy

import pytest

from experiments.business import route_poll as replay
from triage.kube import KubeResult


def burst(delay=1):
    raw, logs = [], []
    tasks = ("viewCart", "addToCart", "viewCart", "checkout") * 2 + ("viewCart",)
    for i, task in enumerate(tasks):
        client, visit = [], []
        session = f"b05e0001-a000-4444-a111-{i:012d}"

        def operation(method, route, status, client=client):
            client.append({"method": method, "route": route, "status": status, "error": status == 500})

        def request(method, route, status, ms, i=i, visit=visit, session=session):
            fields = {
                "http.req.id": f"private-{i}-{len(visit)}",
                "session": session,
                "http.req.method": method,
                "http.req.path": route,
                "severity": "debug",
            }
            visit.append({**fields, "timestamp": "2026-02-02T00:00:00Z", "message": "request started"})
            visit.append(
                {
                    **fields,
                    "timestamp": f"2026-02-02T00:00:{ms // 1000:02d}.{ms % 1000:03d}Z",
                    "message": "request complete",
                    "http.resp.status": status,
                    "http.resp.took_ms": ms,
                }
            )

        if task == "viewCart":
            operation("GET", "/cart", 500)
        else:
            operation("GET", "/product", 200)
            operation("POST", "/cart", 500)
            request("GET", "/product/" + replay.journey._CURRENT, 200, 100)
            request("POST", "/cart", 302, delay)
        request("GET", "/cart", 500, 180)
        if task == "checkout":
            operation("POST", "/cart/checkout", 200)
            request("POST", "/cart/checkout", 200, 1000)
        raw.append({"requests": client})
        logs.append(visit)
    return raw, logs


def test_only_visit_names_change_and_both_observers_receive_the_same_native_rows(monkeypatch):
    raw, logs = burst()
    before = deepcopy((raw, logs))
    inputs = []

    def result(ok, body):
        inputs.append([json.loads(line) for line in body.splitlines()])
        return KubeResult(ok, body)

    monkeypatch.setattr(replay, "KubeResult", result)
    report, latency = replay._check(raw, logs)
    assert (raw, logs) == before
    assert len(inputs) == 4 and inputs[0] == inputs[1] and inputs[2] == inputs[3]
    assert inputs[0] == [row for visit in logs for row in visit]
    aliases = {}
    for old, new in zip(inputs[0], inputs[2], strict=True):
        assert not new["session"].startswith("b05e0001-")
        assert aliases.setdefault(old["session"], new["session"]) == new["session"]
        assert new == {**old, "session": new["session"]}
    assert len(aliases) == len(set(aliases.values())) == 9
    assert report == {
        "sessions": 9,
        "client_requests": 15,
        "frontend_completions": 19,
        "probe_requests_counted": 0,
        "baseline_reads": 1,
        "extended_reads": 1,
        "identical_observation": True,
        "routes": {
            "GET /product/*": {"n": 4, "status": 200},
            "POST /cart": {"n": 4, "status": 302},
            "GET /cart": {"n": 9, "status": 500},
            "POST /cart/checkout": {"n": 2, "status": 200},
        },
    }
    assert latency["GET /product/*"]["eq100"] == 4
    assert latency["GET /cart"]["ge180"] == 9
    assert latency["GET /cart"]["ge180_5xx"] == 9
    assert latency["POST /cart/checkout"]["ge180_5xx"] == 0
    assert latency["POST /cart/checkout"]["ge1000"] == 2
    assert latency["POST /cart"]["max_ms"] == 1
    for value in ("b05e0001-", "private-", "visitor-", "2026-", replay.journey._CURRENT):
        assert value not in json.dumps([report, latency])


@pytest.mark.parametrize(
    "defect",
    [
        "nonprobe",
        "shared",
        "mixed",
        "extra",
        "missing",
        "client",
        "status",
        "duplicate",
        "timestamp",
    ],
)
def test_discard_mismatched_or_non_synthetic_activity(defect):
    raw, logs = burst()
    if defect == "nonprobe":
        for row in logs[0]:
            row["session"] = "ordinary"
    elif defect == "shared":
        for row in logs[0]:
            row["session"] = logs[1][0]["session"]
    elif defect == "mixed":
        logs[0][0]["session"] = logs[1][0]["session"]
    elif defect == "extra":
        logs[0].extend(deepcopy(logs[0]))
    elif defect == "missing":
        logs[0].pop()
    elif defect == "client":
        raw[1]["requests"][1].update(status=200, error=False)
    elif defect == "status":
        logs[1][3]["http.resp.status"] = 500
    elif defect == "duplicate":
        for row in logs[0]:
            row["http.req.id"] = logs[1][1]["http.req.id"]
    else:
        logs[0][-1].pop("timestamp")
    with pytest.raises(ValueError):
        replay._check(raw, logs)


@pytest.mark.parametrize("fault", ["read", "observation", "absent", "range"])
def test_any_second_read_or_drift_invalidates_the_control(monkeypatch, fault):
    original = replay.route_prompt.observe

    def bad(lifecycle, since, **window):
        stats, sample, snapshot = original(lifecycle, since, **window)
        if snapshot is not None:
            if fault == "read":
                lifecycle._run([], 30)
            elif fault == "observation":
                stats["seconds"] += 1
            elif fault == "absent":
                snapshot = None
            else:
                snapshot["routes"]["POST /cart"]["max_ms"] += 1
        return stats, sample, snapshot

    monkeypatch.setattr(replay.route_prompt, "observe", bad)
    with pytest.raises(ValueError):
        replay._check(*burst())


def test_probe_control_precedes_visitor_projection(monkeypatch):
    calls = []

    def ignored_filter(body, extended):
        calls.append(extended)
        assert all(json.loads(s)["session"].startswith("b05e0001-") for s in body.splitlines())
        return {"requests": 1}, None, [1]

    monkeypatch.setattr(replay, "_read", ignored_filter)
    monkeypatch.setattr(replay.remediate, "describe", lambda *a, **kw: "summary")
    with pytest.raises(ValueError, match="probe"):
        replay._check(*burst())
    assert calls == [False, True]


def test_cli_only_builds_a_local_copy_and_separates_variable_latency(monkeypatch, tmp_path):
    executable, out = tmp_path / "client", tmp_path / "out.json"
    executable.touch()
    roots, requests = [], []

    def copy(root, source):
        assert source == tmp_path and root != source
        roots.append(root)
        root.mkdir()

    def build(root, **options):
        assert root == roots[0] and options == {"journey": "as_is"}

    def services(root, control, events, **options):
        assert root == roots[0] and options == {"amounts": True}
        return nullcontext("http://127.0.0.1:12345")

    def collect(root, python, url, **options):
        assert root == roots[0] and python == executable and url == "http://127.0.0.1:12345"
        assert options == {"capture_headers": False}
        requests.append(1)
        return burst(len(requests))

    monkeypatch.setattr(replay.upstream, "copy_sources", copy)
    monkeypatch.setattr(replay.journey, "_prepare", lambda *a: None)
    monkeypatch.setattr(replay.journey, "_trial", lambda *a: None)
    monkeypatch.setattr(replay.runtime, "offline_build", build)
    monkeypatch.setattr(replay.runtime, "services", services)
    monkeypatch.setattr(replay.journey_trace, "collect_burst", collect)
    for count in (True, 0, 11, 1.5):
        with pytest.raises(ValueError):
            replay.run(tmp_path, executable, count)
    with pytest.raises(ValueError):
        replay.run(None, executable, 1)
    args = [
        "--source",
        str(tmp_path),
        "--client-python",
        str(executable),
        "--repeats",
        "2",
        "--out",
        str(out),
    ]
    replay.main(args)
    data = json.loads(out.read_bytes())
    assert data["synthetic"] and data["repeats"] == 2 and data["per_burst"]["frontend_completions"] == 19
    assert [r["POST /cart"]["max_ms"] for r in data["latency"]] == [1, 2]
    assert data["ge180_5xx_per_burst"] == [9, 9]
    with pytest.raises(SystemExit):
        replay.main(args)
    assert len(roots) == 1 and not roots[0].exists() and requests == [1, 1]
