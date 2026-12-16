"""Propose fresh, single-service reads for an explicitly selected gap. Never dispatch or patch history."""

from __future__ import annotations

from triage import service_projection, service_requirements

_SERVICE = (
    ".items[] | {name:.metadata.name,selector:.spec.selector,"
    "ports:[.spec.ports[]? | {name,protocol,port,targetPort}]}"
)
_SLICE = (
    '.items[] | {svc:.metadata.labels["kubernetes.io/service-name"],'
    "members:[.endpoints[]? | {addresses:.addresses,ready:.conditions.ready}],"
    "ports:[.ports[]? | {name,protocol,port}]}"
)
_SIDES = {"service": ("services",), "slice": ("endpointslices",), "both": ("services", "endpointslices")}


def _require(ok):
    if not ok:
        raise ValueError("cannot select a verified Service comparison")


def _request(service, resource):
    # Neither projection is taken from a stored tool call. The selector
    # semantics differ across the APIs even for related objects.
    _require(type(service) is str and service in service_projection._PORTS)
    is_service = resource == "services"
    _require(is_service or resource == "endpointslices")
    return {
        "name": "kubernetes_jq_query",
        "arguments": {
            "namespace": "boutique",
            "kind": resource,
            "field_selector": "metadata.name=" + service if is_service else None,
            "label_selector": None if is_service else "kubernetes.io/service-name=" + service,
            "jq_expr": _SERVICE if is_service else _SLICE,
        },
    }


def _select(view, call, service, through):
    _require(type(service) is str and service in service_projection._PORTS)
    _require(view["state"] == "ready" and type(call) is int and call > 0)
    if through is None:
        through = view["turns"]
    _require(type(through) is int and 1 <= through <= view["turns"])
    (page,) = [p for p in view["pages"] if p["call"] == call and p["state"] == "checked"]
    _require(page["visible_from"] <= through)
    (item,) = [g for g in page["items"] if g["service"] == service]
    current = item["first"]
    for step in item["later"]:
        if step["visible_from"] > through:
            break
        current = step
    need = current["need"]
    return {
        "call": call,
        "service": service,
        "through": through,
        "basis": list(current["service_calls"]),
        **({k: current[k] for k in ("supplemental", "original")} if "original" in current else {}),
        "selector": current["selector"],
        "need": need,
        "drafts": [_request(service, side) for side in _SIDES.get(need, ())],
    }


def preview(raw, call, service, *, through=None, review_fields=False):
    """Post-run only. The lookup is by archive number, never by order of completion."""
    try:
        return _select(service_requirements.inspect(raw, review_fields=review_fields), call, service, through)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError, OverflowError, RecursionError):
        raise ValueError("cannot select a verified Service comparison") from None
