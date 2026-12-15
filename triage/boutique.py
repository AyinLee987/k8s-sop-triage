"""Shared vocabulary for Online Boutique summaries with no model-written text."""

import re

SERVICES = frozenset(
    [
        "frontend",
        "checkoutservice",
        "recommendationservice",
        "cartservice",
        "redis-cart",
        "productcatalogservice",
        "currencyservice",
        "adservice",
        "shippingservice",
        "paymentservice",
        "emailservice",
        "loadgenerator",
        "promo-feed-sync",
        "catalog-crawler",
        "uptime-checker",
    ]
)
MECHANISMS = {"app", "cpu", "network", "config", "unknown"}


def event_object(value: str) -> bool:
    """Only exact inventory names, with optional namespace and kind, may appear in finish events."""
    match = re.fullmatch(
        r"(?:boutique/)?(?:(?:pod|deployment|service|statefulset)/)?([a-z0-9-]+)", value, re.ASCII | re.I
    )
    return bool(match and match[1] in SERVICES)
