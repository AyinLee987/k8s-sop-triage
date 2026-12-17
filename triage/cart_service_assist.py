"""Choose one Service check from newly paired GET /cart caller failures.

An observation identifies the caller's RPC, never the process that answered.
No guessing from a service string in a free-form error or a model response.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import cart_request_review, cart_service_check, service_assist


@dataclass(frozen=True)
class Witness:
    issued: int
    error_line: int
    completion_line: int


@dataclass(frozen=True)
class Route:
    state: str
    service: str | None = None
    witnesses: tuple[Witness, ...] = ()


@dataclass(frozen=True)
class Result:
    route: Route
    check: service_assist.Check | None = None


def select(messages, *, since_turn=None):
    """Consider only current visible pairs. Keep earlier contradictions and duplicates."""
    try:
        service_assist._closed(messages)
        turn = sum(m["role"] == "assistant" for m in messages)
        if since_turn is not None and (type(since_turn) is not int or not 1 <= since_turn <= turn):
            return Route("invalid")
        index = cart_request_review.review(messages)
        if not index:
            return Route("invalid")
        current, fresh = set(), []
        for row in index["requests"]:
            service = cart_service_check._SERVICES.get(row["outcome"])
            if service is None:
                continue
            # One witness per request, even with duplicate pages in a parallel batch.
            pairs = [r for r in row["references"] if "rpc" in r]
            if not pairs or pairs[-1]["turn"] != turn:
                continue
            current.add(service)
            first = pairs[0]
            if first["turn"] == turn:
                fresh.append(Witness(first["issued"], first["error_line"], first["completion_line"]))
        if not current:
            return Route("no_pair")
        if len(current) != 1:
            return Route("ambiguous")
        if not fresh:
            return Route("repeat")
        (service,) = current
        return Route("selected", service, tuple(fresh))
    except cart_request_review._INVALID:
        return Route("invalid")


def run(messages, *, budget, dispatch_batch, since_turn=None):
    """After a completed batch, optionally hand one fixed check to the host.

    No change boundary is inferred from log timestamps. An explicit boundary
    affects Service observations, never conflict checks on request identity.
    See service_assist.run for the synchronous callback and failure contract.
    """
    route = select(messages, since_turn=since_turn)
    if route.state != "selected":
        return Result(route)
    check = service_assist.run(
        messages, route.service, budget=budget, dispatch_batch=dispatch_batch, since_turn=since_turn
    )
    return Result(route, check)
