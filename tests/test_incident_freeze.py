"""Contract checks for the local incident corpus."""

import json

import pytest

from scripts import incident_freeze as f

USER = "02aeed24-676f-4151-90de-c2b8060cd8b4"
ERROR = "failed to complete the order: failed to charge card: Unimplemented desc = Method not found!"
NS = "sop-copy-01234567abcd"


def message(name, key="a", session=USER, error=ERROR, code=500):
    row = {
        "http.req.method": "POST",
        "http.req.path": "/cart/checkout",
        "message": name,
        "http.req.id": key,
        "session": session,
    }
    if name == "request error":
        row["error"] = error
    else:
        row["http.resp.status"] = code
    return json.dumps(row)


def test_alias_and_binding():
    a = f.Aliases()
    source = [message("request error"), message("request complete")]
    lines = [a.body(s) for s in source]
    assert USER not in str(lines)
    assert json.loads(lines[0])["session"] == a.text(USER)
    assert f.validity("\n".join(lines)) == f.validity("\n".join(source))
    assert f.validity("\n".join(lines))["method_unknown"] == 1


@pytest.mark.parametrize("bad", ["new session", "double", "repeated error"])
def test_conflicting_ids_rejected(bad):
    first = message("request error")
    last = message("request complete", session="b" if bad == "new session" else USER)
    lines = [first, last]
    if bad == "double":
        lines.append(last)
    if bad == "repeated error":
        lines.append(first)
    with pytest.raises(ValueError):
        f.validity("\n".join(lines))


def test_another_request_rejection_and_other_error_do_not_prove_this_method():
    lines = [
        message("request error"),
        message("request complete", key="b"),
        message("request error", key="b", error="card rejected"),
    ]
    result = f.validity("\n".join(lines))
    assert (
        result["failed"] == 1
        and not result["method_unknown"]
        and not result["charge_error"]
    )


@pytest.mark.parametrize(
    "s",
    [
        "PaymentService#Charge invoked with request X",
        "Transaction processed: X",
        "token=X",
        "contact x@host.invalid",
        "X" * 4201,
    ],
)
def test_mask_payments_identifiers_and_addresses(s):
    body = f.Aliases().body(
        json.dumps({"message": s, "spread": "X", "order": {"card": "X"}})
    )
    assert "X" not in body and "@" not in body


def test_boundary_uses_prefix_timestamp():
    def line(n):
        return (
            f.stamp(n)
            + " "
            + json.dumps({"timestamp": f.stamp(n + 2), "message": "line"})
        )

    out = f.window_measurement("\n".join(line(i) for i in range(1, 6)), 2, 5)
    assert out.splitlines() == [line(i).split(" ", 1)[1] for i in (2, 3, 4)]


def test_cleanup_preserves_service_names_and_revision():
    def service(name, port):
        return {"metadata": {"name": name}, "spec": {"ports": [{"port": port}]}}

    def workload(name, nested, address):
        body = {
            "containers": [
                {
                    "name": "server",
                    "env": [
                        {"name": "PAYMENT_SERVICE_ADDR", "value": address},
                        {
                            "name": "PRODUCT_CATALOG_SERVICE_ADDR",
                            "value": f.plan.catalogue(NS),
                        },
                        {"name": "RELEASE_TAG", "value": f.plan.RELEASE},
                    ],
                }
            ]
        }
        return {
            "metadata": {"name": name},
            "spec": {"template": {"spec": body}} if nested else body,
        }

    data = {
        "services": [
            service("paymentservice", 50051),
            service("emailservice", 5000),
            service("productcatalogservice", 3550),
        ],
        "pods": [workload("checkoutservice-p", False, f.plan.TARGET)],
        "deployments": [workload("checkoutservice", True, f.plan.TARGET)],
        "replicasets": [
            workload("checkoutservice-a", True, f.plan.GOOD),
            workload("checkoutservice-b", True, f.plan.TARGET),
        ],
    }
    f.validate_endpoints(NS, data)
    data["services"].pop()
    with pytest.raises(ValueError):
        f.validate_endpoints(NS, data)


def test_match_endpoint_including_uid_and_readiness():
    target = {"namespace": NS, "name": "test-pod", "kind": "Pod", "uid": "unique"}
    pod = {
        "metadata": {**target, "labels": {"app": "test"}},
        "status": {"podIP": "127.0.0.1"},
    }
    port = {"protocol": "TCP", "port": 5000, "targetPort": 8080}
    service = {
        "metadata": {"namespace": NS, "name": "test"},
        "spec": {"ports": [port], "selector": {"app": "test"}},
    }
    ep = {
        "conditions": {"ready": True},
        "targetRef": target,
        "addresses": ["127.0.0.1"],
    }
    sl = {
        "metadata": {"labels": {"kubernetes.io/service-name": "test"}},
        "ports": [{"port": 8080, "protocol": "TCP"}],
        "endpoints": [ep],
    }
    view = {"pods": [pod], "endpointslices": [sl], "services": [service]}
    assert f.route(view, "test") == (5000, 8080)
    for obj, key, value in [
        (target, "uid", "other"),
        (target, "namespace", "default"),
        (ep, "addresses", ["127.0.0.2"]),
        (ep["conditions"], "ready", False),
        (port, "targetPort", 8081),
    ]:
        previous = obj[key]
        obj[key] = value
        with pytest.raises(ValueError):
            f.route(view, "test")
        obj[key] = previous
