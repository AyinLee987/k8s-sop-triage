"""User traffic for new Boutique observations and replay of versioned measurements."""

CURRENT = "user-v2"
PREVIOUS_SUMMARY = "http-v2"
PREVIOUS_OBSERVATION = "frontend-v4"
PAGE_SUMMARY = "http-v3"
SUMMARY_REVISION = "http-v4"
HTTP_SUMMARIES = (PREVIOUS_SUMMARY, PAGE_SUMMARY, SUMMARY_REVISION)
POLL_WAIT = "poll_wait"
SINCE = "since"
ELAPSED = "elapsed"
CLOCK_LABELS = {
    POLL_WAIT: "轮询累计等待",
    SINCE: "从查询起点至读取结束约",
    ELAPSED: "从开始监控至读取结束约",
}
OBSERVATION_REVISION = "frontend-v5"
HEALTH_PATH = "/_healthz"
HEALTH_SESSIONS = ("x-readiness-probe", "x-liveness-probe")


def investigation_delay(sc) -> float:
    """Validate the pilot's wait before any reservation or change to a workload."""
    from math import isfinite

    value = sc.get("investigate_after_s")
    if sc.get("app") != "boutique" or value is None:
        return 0.0
    try:
        delay = float(value)
    except (TypeError, ValueError, OverflowError):
        delay = -1
    if type(value) is bool or not isfinite(delay) or delay < 0:
        raise ValueError("investigate_after_s must be a finite non-negative duration")
    return delay


def revisions() -> dict[str, str]:
    """Identity of a new Boutique observation, for plan and receipt checks."""
    return {
        "traffic_scope": CURRENT,
        "summary_revision": SUMMARY_REVISION,
        "observation_revision": OBSERVATION_REVISION,
    }


def is_health(path, session) -> bool:
    """Match the manifest. Also exclude health requests without their cookie."""
    return path == HEALTH_PATH or session in HEALTH_SESSIONS


def recorded_scope(record: dict):
    """Old measurements lack a scope marker and included health checks."""
    stats = record.get("observed", record.get("before"))
    if not isinstance(stats, dict) or "traffic_scope" not in stats:
        return None
    return CURRENT if stats["traffic_scope"] == CURRENT else "unknown"
