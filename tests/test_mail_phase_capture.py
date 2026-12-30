from copy import deepcopy

import pytest

from scripts import mail_phase_capture as m

NS = "sop-copy-" + "a" * 12
IPS = ("10.244.0.11", "10.244.0.12", "10.244.0.13")


def test_only_local_routes():
    before, old = deepcopy(m.lab.render(NS))
    after, items = m.render(NS)
    assert before == after and len(items) == 18
    for src, obj in zip(old, items, strict=True):
        if src["metadata"]["name"] in ("checkout-a", "checkout-b"):
            server, observer = obj["spec"]["containers"]
            assert (
                observer["imagePullPolicy"] == "Never"
                and not observer["securityContext"]["privileged"]
            )
            assert observer["command"][:4] == ["python", "-B", "-u", "-c"]
            assert "127.0.0.1:" in observer["command"][-1]
            obj["spec"]["containers"].pop()
            env = {k["name"]: k for k in server["env"]}
            for key, port, previous in (
                ("CART_SERVICE_ADDR", 17070, "cartservice:7070"),
                ("EMAIL_SERVICE_ADDR", 15000, "emailservice:5000"),
            ):
                assert env[key]["value"] == f"127.0.0.1:{port}"
                env[key]["value"] = previous
        assert src == obj


@pytest.mark.parametrize("stage", range(4))
def test_client_identity(stage):
    p = m.client_pod(NS, stage, IPS)
    original = m.client.pod(NS, stage, IPS, clocked=True)
    cmd = p["spec"]["containers"][0]["command"]
    assert "hashlib.sha256(result.order_id.encode()).hexdigest()" in cmd[-1]
    assert "order_id)" not in cmd[-1].split("print(")[-1]
    cmd[-1] = original["spec"]["containers"][0]["command"][-1]
    assert p == original


@pytest.mark.parametrize("stage", [True, 0.5, 4, -1])
def test_reject_unknown_stage(stage):
    with pytest.raises(ValueError):
        m.client_pod(NS, stage, IPS)
