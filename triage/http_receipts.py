"""Match per-hop response receipts in the isolated Locust journey experiment.

The association comes only from the ordered response headers and a complete
frontend export. Swapping receipt groups between indistinguishable client
outcomes requires independent evidence to detect.
"""

from __future__ import annotations

import re
from hashlib import sha256

from triage.http_links import Hop, Request

_UUID4 = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
)
_DIGEST = re.compile(r"[0-9a-f]{64}")
_VIEW = ("GET", "/cart")
_PRODUCT = ("GET", "/product")
_ADD = ("POST", "/cart")
_CHECKOUT = ("POST", "/cart/checkout")
_LAYOUTS = ((_VIEW,), (_PRODUCT, _ADD), (_PRODUCT, _ADD, _CHECKOUT))


def digest(request_id: str) -> str:
    """Hash a canonical frontend request UUID in the response-ID namespace."""
    if type(request_id) is not str or not _UUID4.fullmatch(request_id):
        raise ValueError("expected a canonical v4 request UUID")
    return sha256(b"journey-response-v1" + request_id.encode("ascii")).hexdigest()


def _key(value):
    if type(value) is not str or not _DIGEST.fullmatch(value) or value == "0" * 64:
        raise ValueError("invalid response digest")
    return value


def _hop(value):
    # Dataclasses do not enforce annotations. In particular, a float code can
    # otherwise compare equal to an integer code in the expected chain.
    if (
        type(value) is not Hop
        or vars(value).keys() != {"method", "route", "status"}
        or type(value.method) is not str
        or type(value.route) is not str
        or type(value.status) is not int
    ):
        raise ValueError("invalid HTTP observation")
    return Hop(value.method, value.route, value.status)


def _request(client, receipts, available):
    if type(receipts) is not list or not 1 <= len(receipts) <= 2:
        raise ValueError("missing or extra response receipts")
    chain = (client,)
    if (client.method, client.route) == _ADD:
        if len(receipts) == 2:
            chain = (Hop(*_ADD, 302), Hop(*_VIEW, client.status))
        elif client.status != 500:
            raise ValueError("successful cart addition requires its redirect")
    if len(receipts) != len(chain):
        raise ValueError("unexpected redirect")
    indices = []
    for key, expected in zip(receipts, chain, strict=True):
        # Each response must be used exactly once across the entire batch.
        match = available.pop(_key(key), None)
        if match is None or match[1] != expected:
            raise ValueError("missing, repeated or inconsistent response")
        indices.append(match[0])
    return Request(client, chain, tuple(indices))


def link(
    tasks: list[list[Hop]],
    receipts: list[list[list[str]]],
    frontend: list[tuple[str, Hop]],
) -> tuple[tuple[Request, ...], ...]:
    """Return requests in task order with zero-based positions in the frontend export.

    Receipt order within a request is authoritative. Export order is arbitrary.
    Reject the whole batch if either projection is incomplete or contradictory.
    """
    if (
        type(tasks) is not list
        or not 1 <= len(tasks) <= 512
        or type(receipts) is not list
        or len(receipts) != len(tasks)
        or type(frontend) is not list
        or not len(tasks) <= len(frontend) <= 4 * len(tasks)
    ):
        raise ValueError("invalid lab batch")
    available = {}
    for i, entry in enumerate(frontend):
        if type(entry) is not tuple or len(entry) != 2:
            raise ValueError("invalid frontend record")
        key = _key(entry[0])
        if key in available:
            raise ValueError("duplicate frontend response")
        available[key] = (i, _hop(entry[1]))

    result = []
    for task, groups in zip(tasks, receipts, strict=True):
        if (
            type(task) is not list
            or not 1 <= len(task) <= 3
            or type(groups) is not list
            or len(groups) != len(task)
        ):
            raise ValueError("invalid task manifest")
        clients = tuple(_hop(row) for row in task)
        if tuple((r.method, r.route) for r in clients) not in _LAYOUTS or any(
            r.status not in (200, 500) for r in clients
        ):
            raise ValueError("unexpected Locust operation")
        result.append(
            tuple(
                _request(client, group, available)
                for client, group in zip(clients, groups, strict=True)
            )
        )
    if available:
        raise ValueError("unclaimed frontend response")
    return tuple(result)
