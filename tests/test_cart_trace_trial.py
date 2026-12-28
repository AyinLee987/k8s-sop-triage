import json

import pytest

from experiments.business.cart_trace_pod import render
from scripts import cart_trace_trial as trial


def fixture():
    tid = "1" * 32
    parent = "a" * 16
    sid = "2" * 16
    obs = []
    base = {"trace": tid, "service": "frontend", "status": 0, "lost": 0}
    spans = [
        {
            **base,
            "id": sid,
            "name": "frontend",
            "kind": 2,
            "parent": parent,
            "start": 100,
            "end": 800,
            "attrs": {
                "http.method": "POST",
                "http.target": "/cart",
                "http.status_code": 302,
            },
        }
    ]
    for i, (service, method) in enumerate(
        zip(trial.SERVICES, trial.METHODS, strict=True), 3
    ):
        key = str(i) * 16
        spans.append(
            {
                **base,
                "id": key,
                "parent": sid,
                "name": service + "/" + method,
                "kind": 3,
                "start": 100 * i,
                "end": 100 * i + 90,
                "attrs": {
                    "rpc.method": method,
                    "rpc.service": service,
                    "rpc.system": "grpc",
                    "rpc.grpc.status_code": 0,
                },
            }
        )
        obs.append([method, [f"00-{tid}-{key}-01"], 50])
    visit = {
        "visit": "s",
        "trace": tid,
        "parent": parent,
        "code": 302,
        "redirect": True,
        "paused": 0,
        "observed": obs,
    }
    logs = [
        {
            "message": m,
            "http.req.method": "POST",
            "http.req.path": "/cart",
            "http.req.id": "r",
            "http.resp.status": 302,
            "http.resp.took_ms": 0,
            "session": "s",
        }
        for m in ("request started", "request complete")
    ]
    return visit, spans, logs


def test_unordered_export():
    v, s, logs = fixture()
    assert trial.verify_visit(v, s[::-1], logs) == [0, 700, 90, 90, 200, 0, 50, 50]


@pytest.mark.parametrize(
    "fault",
    [
        "session",
        "method",
        "extra",
        "repeat",
        "missing",
        "parent",
        "trace",
        "coincident",
        "outside",
        "overlap",
        "kind",
        "status",
        "wrong_rpc",
        "wrong_parent",
        "retry",
        "dropped",
    ],
)
def test_invalid_links(fault):
    v, s, f = fixture()
    if fault == "session":
        f[0]["session"] = "other"
    if fault == "method":
        f[0]["http.req.method"] = "GET"
    if fault == "extra":
        s.append(s[0])
    if fault == "repeat":
        s[1]["id"] = s[2]["id"]
    if fault == "missing":
        s.pop()
    if fault == "parent":
        s[1]["parent"] = s[2]["id"]
    if fault == "trace":
        s[2]["trace"] = "d" * 32
    if fault == "coincident":
        s[1]["end"] = s[1]["start"]
    if fault == "outside":
        s[0]["end"] = 480
    if fault == "overlap":
        s[1]["end"] = 401
    if fault == "kind":
        s[0]["kind"] = 3
    if fault == "status":
        s[1]["status"] = 2
    if fault == "wrong_rpc":
        s[1]["attrs"]["rpc.method"] = "AddItem"
    if fault == "wrong_parent":
        v["observed"][0][1] = v["observed"][1][1]
    if fault == "retry":
        v["observed"].append(v["observed"][1])
    if fault == "dropped":
        s[1]["lost"] = 1
    with pytest.raises(ValueError):
        trial.verify_visit(v, s, f)


def test_loopback_only():
    _ns, pod = render("sop-trace-112233445566", "reverse")
    spec = pod["spec"]
    assert not spec["automountServiceAccountToken"]
    assert spec["dnsConfig"] == {"nameservers": ["127.0.0.1"]}
    server, reader = spec["containers"]
    env = {x["name"]: x["value"] for x in server["env"]}
    assert env["ENABLE_TRACING"] == "1"
    assert env["COLLECTOR_SERVICE_ADDR"] == "127.0.0.1:14317"
    assert env["OTEL_SERVICE_NAME"] == "frontend"
    assert reader["command"][-1] == "reverse"
    compile(reader["command"][-2], "reader", "exec")


def test_samples_and_missing_denominator():
    batches = json.loads(trial.LEDGER.read_text(encoding="utf-8"))
    data = trial.audit(batches)
    assert data["totals"]["complete"] == data["totals"]["planned"] == 30
    assert data["totals"]["inside"] == data["totals"]["upload"] == 6
    assert [data["scores"]["bound_" + m]["both"] for m in trial.MASKS] == [
        6,
        12,
        12,
        30,
    ]
    assert not any(v["wrong_calls"] for v in data["scores"].values())
    batches[0]["rows"][1][2] = None
    with pytest.raises(ValueError):
        trial.audit(batches)
    batches[0]["issues"] = {"missing": 1}
    other = trial.audit(batches)
    assert (
        other["totals"]["planned"] == 30 and other["scores"]["seen_both"]["both"] == 29
    )
