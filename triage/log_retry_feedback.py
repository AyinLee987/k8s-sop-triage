"""R233. Separate a specific kubectl log-read failure from an ambiguous one.

The reader still accounts for and returns every error. Only the feedback varies.
"""

from __future__ import annotations

import re

ORIGINAL = "Kubernetes query failed or object no longer available. Check the exact name and container."
MISSING = "Pod NotFound in this namespace at query time."
ADVICE = " Check name, UID and time window. Changing the container cannot recover a missing Pod. Do not attribute other replicas' logs to it."


def missing(words, returncode, stderr):
    """Fail closed on wrong namespace, mixed errors, names, resources or invalid syntax."""
    if (
        type(returncode) is not int
        or returncode != 1
        or type(stderr) is not bytes
        or len(words) not in (2, 3)
        or words[0] != "logs"
        or not all(
            type(x) is str and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,125}", x)
            for x in words[1:]
        )
    ):
        return False
    message = stderr.strip()
    label = words[1].encode("ascii")
    expected = (
        b'error: error from server (NotFound): pods "'
        + label
        + b'" not found in namespace "boutique"'
    )
    return message == expected


def feedback(arm, not_found):
    if arm not in ("A", "B", "C") or type(not_found) is not bool:
        raise ValueError("invalid experiment arm or status")
    if not_found and arm != "A":
        return MISSING + (ADVICE if arm == "C" else "")
    return ORIGINAL


class QueryFailure(ValueError):
    def __init__(self, absent):
        self.absent = absent
        super().__init__(ORIGINAL)


def count_retries(records):
    """Count repeated NotFound by object, resetting when a positive identity read intervenes.

    Records are in *server* order. A tool response can be emitted while another request
    has already been queued. Nothing here infers the model saw a response.
    """
    pending = {}
    failed = []
    repeats = []
    recovered = []
    for i, row in enumerate(records, 1):
        if i != row["n"] or row["state"] not in ("ok", "other", "missing"):
            raise ValueError("out of order record or unknown state")
        state = row["state"]
        for k in row.get("confirmed", []):
            if state != "ok":
                raise ValueError("confirmation must come from a successful query")
            pending.pop(k, None)
        if "pod" not in row:
            if state == "missing":
                raise ValueError("missing status needs a log target")
            continue
        pod = row["pod"]
        if state == "ok":
            if pod in pending:
                recovered.append([pending.pop(pod)[0], i])
        elif state == "missing":
            failed.append(i)
            scoped = row["container"]
            if type(scoped) is not bool:
                raise ValueError("missing container flag")
            if pod in pending:
                first, previous, prior_specific = pending[pod]
                repeats.append([first, previous, i, not prior_specific and scoped])
            else:
                first = i
            pending[pod] = (first, i, scoped)
    return {"missing": failed, "repeat": repeats, "recovered": recovered}
