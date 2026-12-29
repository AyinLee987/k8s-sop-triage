"""Render the isolated R184 read-only page experiment. No cluster calls."""

from __future__ import annotations

from copy import deepcopy

from experiments.business import incident_copy as base

SHARED = frozenset(
    {
        "cartservice",
        "redis-cart",
        "recommendationservice",
        "currencyservice",
        "productcatalogservice",
    }
)
PAIRED = ("frontend", "adservice")
SIDES = ("a", "b")


def _lane(source, side):
    """Give each arm its own service selector while keeping the base service account."""
    obj = deepcopy(source)
    meta, spec = obj["metadata"], obj["spec"]
    original = meta["name"]
    name = f"{original}-{side}"
    base.require(
        original in PAIRED and side in SIDES and meta["labels"]["app"] == original
    )
    meta["name"] = meta["labels"]["app"] = name
    if obj["kind"] == "Service":
        base.require(spec["selector"] == {"app": original})
        spec["selector"]["app"] = name
        return obj

    template = spec["template"]
    base.require(
        obj["kind"] == "Deployment"
        and spec["selector"] == {"matchLabels": {"app": original}}
        and template["metadata"]["labels"]["app"] == original
    )
    spec["selector"]["matchLabels"]["app"] = name
    template["metadata"]["labels"]["app"] = name
    if original == "frontend":
        (server,) = template["spec"]["containers"]
        (addr,) = [v for v in server["env"] if v["name"] == "AD_SERVICE_ADDR"]
        base.require(addr["value"] == "adservice:9555")
        addr["value"] = f"adservice-{side}:9555"
    return obj


def render(ns):
    """Use only the pinned, restricted base, without release patches or traffic jobs."""
    namespace, items, *_ = base.render(ns)
    objects = []
    for obj in items:
        name, kind = obj["metadata"]["name"], obj["kind"]
        if name not in SHARED and name not in PAIRED:
            continue
        base.require(kind in ("ServiceAccount", "Service", "Deployment"))
        if name in PAIRED and kind != "ServiceAccount":
            objects.extend(_lane(obj, side) for side in SIDES)
        else:
            objects.append(obj)

    names = SHARED | {f"{key}-{side}" for key in PAIRED for side in SIDES}
    for kind, expected in (
        ("Service", names),
        ("Deployment", names),
        ("ServiceAccount", (SHARED - {"redis-cart"}) | set(PAIRED)),
    ):
        found = [o["metadata"]["name"] for o in objects if o["kind"] == kind]
        base.require(len(found) == len(expected) and set(found) == expected)
    return namespace, objects
