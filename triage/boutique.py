"""Shared vocabulary for Online Boutique summaries with no model-written text."""

import random
import re

# Both the lifecycle and the batch fingerprint read these repository-relative files.
BASELINE_FILE = "boutique/kubernetes-manifests-v0.10.3.yaml"
AMBIENT_FILE = "boutique/ambient-v4.yaml"
NOISE_CONFIG = "ops-scripts.yaml"
NOISE_WORKLOADS = {
    "failing_job": ("stats-report-job.yaml", "job/stats-report"),
    "old_oomkill": ("log-shipper.yaml", "deployment/log-shipper"),
}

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


def choose_noise(mode, sid, repeat, catalog, *, boutique):
    """Keep lab sampling order and seeds. Boutique draws only independent workloads."""
    if mode in ("", "none"):
        return []
    population = [n["id"] for n in catalog if not boutique or n["id"] in NOISE_WORKLOADS]
    if not population or len(population) != len(set(population)):
        raise ValueError("empty or repeated noise candidate")
    if mode == "random":
        rng = random.Random(f"{sid}#{repeat}")
        return sorted(rng.sample(population, rng.randint(1, len(population))))
    names = mode.split(",")
    if len(set(names)) != len(names) or not set(names) <= set(population):
        raise ValueError("unsupported or repeated noise for this application")
    return names
