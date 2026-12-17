"""Exact optional jq suffix for caller-specific ports on an otherwise unfiltered page."""

from __future__ import annotations

SERVICES = {
    "cartservice.GetCart": "cartservice",
    "shippingservice.GetQuote": "shippingservice",
    "currencyservice.Convert": "currencyservice",
}
ALIAS = "slicePorts"
FIELDS = "if (.ports == null) then (null) else [.ports[] | {name,protocol,port}] end"


def suffix(service):
    if type(service) is not str or service not in SERVICES.values():
        raise ValueError("unknown caller")
    return (
        ' + (if .metadata.labels["kubernetes.io/service-name"]=="'
        + service
        + '" then {'
        + ALIAS
        + ":"
        + FIELDS
        + "} else {} end)"
    )


def insert(expr, service):
    last = expr.rindex("}") + 1
    return expr[:last] + suffix(service) + expr[last:]


def split(expr):
    """Return an ordinary projection for schema parsing only, plus the exact row restriction."""
    if not isinstance(expr, str) or "+" not in expr:
        return expr, None
    if len(expr) <= 4096:
        for service in SERVICES.values():
            token = suffix(service)
            head, found, tail = expr.partition(token)
            if found and head.endswith("}") and "+" not in head and tail.strip(" \t\n\r") in ("", "]"):
                return head[:-1] + "," + ALIAS + ":" + FIELDS + "}" + tail, service
    # The ordinary parser still handles a plus inside a quoted filter literal.
    return expr, None
