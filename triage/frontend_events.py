"""Exclusions shared by the collector and the offline frontend evidence readers."""

from __future__ import annotations

import json

# In the default Boutique manifests the Pod name is also the container hostname.
BOUTIQUE_POD_FIELDS = ("pod", "pod_name", "hostname")

# Non-OK codes printed at the frontend by the pinned Go gRPC clients.
RPC_CODES = (
    "Canceled|Unknown|InvalidArgument|DeadlineExceeded|NotFound|AlreadyExists|PermissionDenied|"
    "ResourceExhausted|FailedPrecondition|Aborted|OutOfRange|Unimplemented|Internal|Unavailable|"
    "DataLoss|Unauthenticated"
)


def ambiguous_ids(line, kinds=("request complete", "request error")):
    """A duplicate-key event can veto a match, never establish one.

    Only recover top-level identifiers. Retain all duplicate keys and
    distinguish JSON objects (tuples of pairs) from arrays (lists).
    """
    try:
        fields = json.loads(line, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        return ()
    if not isinstance(fields, tuple) or not any(k == "message" and v in kinds for k, v in fields):
        return ()
    return dict.fromkeys(v for k, v in fields if k == "http.req.id" and isinstance(v, str) and v)


def app_source(row):
    return all(row.get(key, "server") == "server" for key in ("container", "container_name"))


def frontend_source(row, *, namespace):
    """Raw frontend JSON has no stream labels. Reject explicit conflicting labels."""
    return (
        app_source(row)
        and row.get("namespace", namespace) == namespace
        and row.get("app", "frontend") == "frontend"
    )


def boutique_row(row, pod):
    """A pre-scoped frontend row may lack labels, but cannot contradict its source."""
    return frontend_source(row, namespace="boutique") and all(
        row.get(key, pod) == pod for key in BOUTIQUE_POD_FIELDS
    )


def error_level(row, *, required=False):
    values = [row[k] for k in ("severity", "level") if k in row]
    return (not required or bool(values)) and all(isinstance(v, str) and v.lower() == "error" for v in values)
