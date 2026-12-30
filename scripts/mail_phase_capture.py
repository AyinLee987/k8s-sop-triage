"""R295. Render only the single-tenant, synthetic Online Boutique copy.

The extra container observes two methods from inside each checkout Pod. Its
timer covers the wait and downstream RPC but excludes the local client hop.
"""

from __future__ import annotations

from copy import deepcopy

from experiments.business import checkout_probe_client as client
from experiments.business import checkout_probe_pair as lab
from experiments.business import mail_phase_fixture as fixture
from scripts import checkout_mail_receipts as mail

need = mail.require


def client_pod(ns, stage, ips):
    """Check receipt order identity in addition to the existing R172 order checks."""
    need(type(stage) is int and 0 <= stage <= 3)
    pod = client.pod(ns, stage, ips, clocked=True)
    cmd = pod["spec"]["containers"][0]["command"]
    src = cmd[-1]
    pairs = [
        ("orders = set()", "orders = set()\n    ids = []\n    import hashlib"),
        (
            "orders.add(result.order_id)",
            "orders.add(result.order_id)\n                    ids.append(hashlib.sha256(result.order_id.encode()).hexdigest())",
        ),
        ('"clocks": clocks', '"clocks": clocks, "ids": ids'),
    ]
    for old, new in pairs:
        need(src.count(old) == 1)
        src = src.replace(old, new)
    compile(src, "<test-client>", "exec")
    cmd[-1] = src
    return pod


def render(ns):
    namespace, items = lab.render(ns)
    need(len(items) == 18)
    for r in items:
        name = r["metadata"]["name"]
        if r["kind"] != "Pod":
            continue
        spec = r["spec"]
        (server,) = spec["containers"]
        need(spec["automountServiceAccountToken"] is False)
        if name == lab.PODS["E"]:
            need(server["image"] == mail.IMAGE)
        if name not in (lab.PODS["L"], lab.PODS["M"]):
            continue
        side = "A" if name == lab.PODS["L"] else "B"
        routes = {
            "CART_SERVICE_ADDR": ("cartservice:7070", 17070),
            "EMAIL_SERVICE_ADDR": ("emailservice:5000", 15000),
        }
        for var, (old, port) in routes.items():
            (field,) = (e for e in server["env"] if e["name"] == var)
            need(field["value"] == old)
            field["value"] = f"127.0.0.1:{port}"
        # Use the same restricted image and security settings as the isolated client.
        template = client.pod(ns, 0, ("10.244.0.11", "10.244.0.12", "10.244.0.13"))
        extra = deepcopy(template["spec"]["containers"][0])
        extra["name"] = "observer"
        extra["command"][-1] = fixture.render(side)
        extra["resources"]["limits"] = {"cpu": "500m", "memory": "160Mi"}
        spec["containers"].append(extra)
    return namespace, items
