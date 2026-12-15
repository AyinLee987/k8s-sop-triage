"""User traffic for new Boutique observations and replay of versioned measurements."""

CURRENT = "user-v2"
PREVIOUS_SUMMARY = "http-v2"
PREVIOUS_OBSERVATION = "frontend-v4"
SUMMARY_REVISION = "http-v3"
OBSERVATION_REVISION = "frontend-v5"
HEALTH_PATH = "/_healthz"
HEALTH_SESSIONS = ("x-readiness-probe", "x-liveness-probe")


def is_health(path, session) -> bool:
    """Match the manifest. Also exclude health requests without their cookie."""
    return path == HEALTH_PATH or session in HEALTH_SESSIONS


def recorded_scope(record: dict):
    """Old measurements lack a scope marker and included health checks."""
    stats = record.get("observed", record.get("before"))
    if not isinstance(stats, dict) or "traffic_scope" not in stats:
        return None
    return CURRENT if stats["traffic_scope"] == CURRENT else "unknown"
