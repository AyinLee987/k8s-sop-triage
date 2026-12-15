"""Shared vocabulary for Online Boutique summaries with no model-written text."""

import re

# Keep the reset order stable. Ambient workloads are never remediation targets.
BOUTIQUE_DEPLOYMENTS = (
    "adservice",
    "cartservice",
    "checkoutservice",
    "currencyservice",
    "emailservice",
    "frontend",
    "loadgenerator",
    "paymentservice",
    "productcatalogservice",
    "recommendationservice",
    "redis-cart",
    "shippingservice",
)
AMBIENT_DEPLOYMENTS = ("promo-feed-sync", "uptime-checker", "catalog-crawler")
SERVICES = frozenset(BOUTIQUE_DEPLOYMENTS + AMBIENT_DEPLOYMENTS)
MECHANISMS = {"app", "cpu", "network", "config", "unknown"}


def event_object(value: str) -> bool:
    """Only exact inventory names, with optional namespace and kind, may appear in finish events."""
    match = re.fullmatch(
        r"(?:boutique/)?(?:(?:pod|deployment|service|statefulset)/)?([a-z0-9-]+)", value, re.ASCII | re.I
    )
    return bool(match and match[1] in SERVICES)
