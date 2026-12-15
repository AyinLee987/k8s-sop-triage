"""Checks shared by live recovery decisions and offline repair replay."""

from __future__ import annotations

from triage import traffic_scope

CHECKOUT_P50_LIMIT_MS = 200  # BoutiqueCheckoutSlow (monitoring/loki-rules-boutique.yaml)
_COUNTS = (
    "requests",
    "slow_180ms",
    "http_500",
    "duplicate_requests",
    "invalid_requests",
    "checkout_attempts",
    "checkout_succeeded",
    "checkout_failed",
    "card_rejected",
    "legacy_card_rejected",
    "excluded_health_lines",
)


def recovered(obs: dict) -> bool:
    """Apply the live gate to populated counters, ignoring the stored verdict."""
    return bool(
        not obs.get("observation_error")
        and obs["requests"] >= 30
        and obs["slow_180ms"] * 50 <= obs["requests"]
        and obs["checkout_succeeded"]
        and obs["http_500"] == obs["checkout_failed"] == obs["card_rejected"]
        and obs["checkout_p50_ms"] <= CHECKOUT_P50_LIMIT_MS
    )


def _duration(ms):
    return type(ms) in (float, int) and 0 <= ms < 2**63


def consistent_observation(obs: dict) -> bool:
    """Check the new aggregate format, including explicit failed reads.

    Unversioned archives retain their original verdict and checks. No aggregate
    can establish that the source really contained every reported request.
    """
    if not isinstance(obs, dict):
        return False
    if "observation_revision" not in obs:
        return True
    if (
        obs["observation_revision"] != traffic_scope.OBSERVATION_REVISION
        or obs.get("summary_revision") != traffic_scope.SUMMARY_REVISION
        or obs.get("traffic_scope") != traffic_scope.CURRENT
        or not _duration(obs.get("seconds"))
        or any(type(obs.get(k)) is not int or obs[k] < 0 for k in _COUNTS)
    ):
        return False

    n, slow = obs["requests"], obs["slow_180ms"]
    orders, good, failed = obs["checkout_attempts"], obs["checkout_succeeded"], obs["checkout_failed"]
    card = obs["card_rejected"]
    if (
        slow > n
        or good + failed != orders
        or orders > n
        or not card <= obs["http_500"] <= n - good
        or card > failed
        or obs["legacy_card_rejected"] not in (0, card)
    ):
        return False

    if not all(k in obs for k in ("checkout_p50_ms", "share_slow", "p50_ms", "p90_ms", "p99_ms")):
        return False
    order_ms = obs["checkout_p50_ms"]
    if not (_duration(order_ms) if orders else order_ms is None):
        return False
    share = obs["share_slow"]
    times = [obs[key] for key in ("p50_ms", "p90_ms", "p99_ms")]
    if n:
        if type(share) not in (float, int) or share != round(slow / n, 3):
            return False
        if any(type(ms) is not int or not _duration(ms) for ms in times) or times != sorted(times):
            return False
    elif share is not None or any(ms is not None for ms in times) or obs["duplicate_requests"]:
        return False

    error = obs.get("observation_error")
    if "observation_error" in obs and error not in (
        "frontend_logs_unavailable",
        "invalid_request_complete",
        "inconsistent_frontend_window",
    ):
        return False
    if (error == "invalid_request_complete") != bool(obs["invalid_requests"]):
        return False
    if error == "frontend_logs_unavailable" and (n or obs["excluded_health_lines"]):
        return False
    return obs.get("resolved") is recovered(obs)
