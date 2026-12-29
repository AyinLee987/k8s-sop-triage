"""Synthetic paired deployment revisions, endpoint references and frontend traffic."""

import json
from types import SimpleNamespace

import pytest

from scripts import incident_slow_freeze as slow
from scripts.incident_freeze import KINDS, stamp

NS = "sop-copy-01234567abcd"
END = 1_800_000_000
FRONT = "frontend-live-pod"


def obj(kind, app, suffix="", **data):
    meta = {
        "namespace": NS,
        "name": app + suffix,
        "uid": app + suffix + "-uid",
        "labels": {"app": app},
        "creationTimestamp": stamp(END - 2000),
    }
    return {"kind": kind, "metadata": meta, **data}


def containers(app, released):
    env = {}
    if app in ("frontend", "recommendationservice"):
        env["PRODUCT_CATALOG_SERVICE_ADDR"] = "productcatalogservice:3550"
    if app == "checkoutservice":
        env.update(slow.CHECKOUT)
    resources = (100, 200)
    if app == "cartservice":
        resources = (200, 300)
        env["REDIS_ADDR"] = "redis-cart:6379"
    if released:
        env["RELEASE_TAG"] = "2026.11.25-4"
        if app in ("frontend", "checkoutservice"):
            limit = 25 if app == "frontend" else 120
            resources = (limit, limit)

    def one(name, request, limit):
        return {
            "name": name,
            "resources": {
                "limits": {"cpu": f"{limit}m"},
                "requests": {"cpu": f"{request}m"},
            },
        }

    result = [one("server", *resources)]
    result[0]["env"] = [{"name": k, "value": v} for k, v in env.items()]
    if app == "cartservice" and released:
        result.append(one("log-shipper", 20, 20))
    return result


def scene():
    data = {k: [] for k in KINDS}
    for app in sorted(slow.boutique.SERVICES):
        current = containers(app, app in slow.CPU)
        states = [
            {
                "name": c["name"],
                "restartCount": 0,
                "ready": True,
                "state": {"running": {"startedAt": stamp(END - 1000)}},
            }
            for c in current
        ]
        pod = obj(
            "Pod",
            app,
            "-live-pod",
            spec={"nodeName": slow.measures.NODE, "containers": current},
            status={"containerStatuses": states, "podIP": "127.0.0.1"},
        )
        data["pods"].append(pod)
        if app in slow.CPU:
            for live in (False, True):
                spec = {
                    "replicas": int(live),
                    "template": {"spec": {"containers": containers(app, live)}},
                }
                data["replicasets"].append(
                    obj("ReplicaSet", app, str(int(live)), spec=spec)
                )
                if live:
                    data["deployments"].append(obj("Deployment", app, spec=spec))
        ports = {"frontend": 80, "checkoutservice": 5050}
        ports.update(
            {a.split(":")[0]: int(a.split(":")[1]) for a in slow.CHECKOUT.values()}
        )
        if app not in ports:
            continue
        target = 8080 if app == "frontend" else ports[app]
        port = {"port": ports[app], "targetPort": target, "protocol": "TCP"}
        data["services"].append(
            obj("Service", app, spec={"selector": {"app": app}, "ports": [port]})
        )
        ref = {k: pod["metadata"][k] for k in ("name", "namespace", "uid")}
        ep = {
            "conditions": {"ready": True},
            "addresses": ["127.0.0.1"],
            "targetRef": {"kind": "Pod", **ref},
        }
        sl = obj(
            "EndpointSlice",
            app,
            endpoints=[ep],
            ports=[{"port": target, "protocol": "TCP"}],
        )
        sl["metadata"]["labels"]["kubernetes.io/service-name"] = app
        data["endpointslices"].append(sl)
    return data


def event(offset, status=200, duration=180, path="/product/p", session="customer"):
    row = {
        "message": "request complete",
        "http.req.method": "GET",
        "http.req.path": path,
        "http.req.id": f"key-{offset}",
        "http.resp.status": status,
        "http.resp.took_ms": duration,
        "session": session,
    }
    return stamp(END + offset) + " " + json.dumps(row)


def capture(
    tmp_path, monkeypatch, *, first=None, window="0%（1/250）", note="", drift=False
):
    scene_data = scene()
    current = {p["metadata"]["labels"]["app"]: p for p in scene_data["pods"]}
    table = f"| {FRONT} | 8 分钟 | 9 | 25 | {window} | 35% |"
    monkeypatch.setattr(slow.measures, "metrics", lambda *args: table)
    clock = iter((END + 1, END + 23))
    for module in (slow, slow.freeze):
        monkeypatch.setattr(module, "time", SimpleNamespace(time=lambda: next(clock)))

    def call(op, kind, *args):
        assert op == "get" and args == ("-n", NS, "-o", "json")
        return json.dumps({"items": scene_data[kind]})

    def logs(pod, container, since, timestamps):
        assert timestamps
        if pod != FRONT:
            return stamp(END - 1) + " " + note if note else ""
        lines = [
            event(-151, 500),
            first or event(-150),
            event(-3, 503, path="/_healthz"),
            event(-2, session=min(slow.remediate.AMBIENT_SESSIONS)),
            event(-1, duration=179, path="/"),
            event(0, 500),
        ]
        if drift and since == stamp(END + 22 - 1000):
            lines.pop(1)
        return "\n".join(lines)

    return slow.capture_slow(NS, current, call, logs, "商城页面慢。", tmp_path)


def test_success(tmp_path, monkeypatch):
    control = capture(tmp_path, monkeypatch)
    assert slow.h.get(tmp_path / "host.json") == control
    assert control["summary"]["requests"] == 2
    assert control["observed"] == {
        "frontend_throttled_periods": 1,
        "frontend_periods": 250,
        "http_5xx": 0,
        "products": 1,
        "slow_180ms": 1,
    }
    source = slow.h.get(tmp_path / "corpus.json")
    assert source["cut"] == stamp(END + 22) and source["start"] == stamp(
        END + 22 - 1000
    )
    assert control["fingerprint"] == slow.h.digest(source) and len(source["logs"]) == 16
    assert "150 秒" in source["ticket"] and slow.RELEASE not in source["ticket"]
    assert all(
        s not in slow.h.encode(source) for s in ("customer", "key-", "FL04", "observed")
    )


@pytest.mark.parametrize(
    "args",
    [
        {"window": "0%（0/23）"},
        {"window": "-"},
        {"first": event(-150, 503)},
        {"first": event(-150, duration=179)},
        {"first": event(-150, path="/")},
    ],
)
def test_no_answering_on_invalid_observation(tmp_path, monkeypatch, args):
    with pytest.raises(ValueError):
        capture(tmp_path, monkeypatch, **args)
    assert (tmp_path / "host.json").exists() and not (tmp_path / "corpus.json").exists()


@pytest.mark.parametrize(
    "args", [{"drift": True}, {"note": "case FL04"}, {"note": "netem"}]
)
def test_bad_evidence(tmp_path, monkeypatch, args):
    with pytest.raises(ValueError):
        capture(tmp_path, monkeypatch, **args)
    assert not (tmp_path / "corpus.json").exists()


def test_release_contract():
    data = scene()
    slow.verify_release(data)

    def one(kind, name):
        return next(r for r in data[kind] if r["metadata"]["name"] == name)

    def server(name):
        return one("replicasets", name)["spec"]["template"]["spec"]["containers"][0]

    for target, key, bad in [
        (server("frontend0")["resources"]["limits"], "cpu", "25m"),
        (server("checkoutservice1")["resources"]["limits"], "cpu", "200m"),
        (server("checkoutservice0")["env"][0], "value", "other:3550"),
        (one("pods", FRONT)["spec"], "nodeName", "wrong"),
        (
            one("endpointslices", "productcatalogservice")["endpoints"][0][
                "conditions"
            ],
            "ready",
            False,
        ),
        (one("replicasets", "cartservice1")["spec"], "replicas", 0),
        (server("recommendationservice1")["env"][-1], "value", "other"),
    ]:
        old = target[key]
        target[key] = bad
        with pytest.raises(ValueError):
            slow.verify_release(data)
        target[key] = old
