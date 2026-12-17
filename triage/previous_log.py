"""Keep a missing previous worker container ID distinct from a failed log read."""

from __future__ import annotations

import re

_POD = re.compile(r"worker-[a-z0-9]+-[a-z0-9]+")
_MISSING = "no_previous_container_id"


def classify(result, pod, previous):
    """Recognize a scoped BadRequest before any display limit or error masking."""
    if (
        previous is not True
        or result.ok is not False
        or result.timed_out is not False
        or not isinstance(result.stderr, str)
        or result.forbidden
        or type(result.code) is not int
        or result.code != 1
        or result.stdout != ""
        or not isinstance(pod, str)
        or len(pod) > 253
        or not _POD.fullmatch(pod)
    ):
        return None
    expected = (
        f'Error from server (BadRequest): previous terminated container "worker" in pod "{pod}" not found'
    )
    if result.stderr not in (expected, expected + "\n", expected + "\r\n"):
        return None
    return {"error": _MISSING, "pod": pod, "previous": True, "container": "worker"}


def matched(log, pod):
    return (
        isinstance(pod, str)
        and len(pod) <= 253
        and bool(_POD.fullmatch(pod))
        and isinstance(log, dict)
        and log.get("previous") is True
        and log == {"error": _MISSING, "pod": pod, "previous": True, "container": "worker"}
    )
