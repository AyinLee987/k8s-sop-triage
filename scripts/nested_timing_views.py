"""Classify the three intervals of one synchronous nested RPC, in nanoseconds."""

from __future__ import annotations

from scripts.recommendation_probe import band

Segments = tuple[bool | None, bool | None, bool | None]
UNKNOWN: Segments = (None, None, None)


def _contained(duration: int) -> bool | None:
    # A short sum bounds every nonnegative part. A long sum cannot locate a wait.
    return False if band(duration) is False else None


def views(total: int, server: int, client: int) -> dict[str, Segments]:
    """Return catalog, remaining server time and remaining outer time in that order."""
    result = dict.fromkeys(("total", "server", "client", "both", "proxy"), UNKNOWN)
    if type(total) is not int or total < 0:
        return result
    result["total"] = (_contained(total),) * 3

    # Validate only what each observer sees, including the nesting it can check.
    sees_server = type(server) is int and 0 <= server <= total
    sees_client = type(client) is int and 0 <= client <= total
    if sees_server:
        outer = band(total - server)
        part = _contained(server)
        result["server"] = (part, part, outer)
        # Deliberately assume no long local work for this comparison only.
        result["proxy"] = (band(server), False, outer)
    if sees_client:
        part = _contained(total - client)
        result["client"] = (band(client), part, part)
    if sees_server and sees_client and client <= server:
        result["both"] = (band(client), band(server - client), band(total - server))
    return result
