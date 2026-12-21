"""Join a single, pre-scoped Boutique product trace to optional independent receipts.

Input uses opaque integer aliases created within one receiver run. Every occurrence
of a span or external parent must use the same alias. Aliases have no sort order.
No response includes identifiers, source text or unrecognized methods.
"""

from __future__ import annotations

from itertools import pairwise

_HTTP = "GET /product"
_GET = "hipstershop.ProductCatalogService/GetProduct"
_LIST = "hipstershop.RecommendationService/ListRecommendations"
_AD = "hipstershop.AdService/GetAds"
_BEFORE = (
    _GET,
    "hipstershop.CurrencyService/GetSupportedCurrencies",
    "hipstershop.CartService/GetCart",
    "hipstershop.CurrencyService/Convert",
    _LIST,
)
_METHODS = frozenset((*_BEFORE, _AD))
_SPAN = {"id", "parent", "method", "code", "start_ns", "end_ns"}
_HOUR = 3_600_000_000_000


def _require(value):
    if not value:
        raise ValueError("invalid or inconsistent product trace")


def _integer(x, low=1, high=2**63 - 1):
    return type(x) is int and low <= x <= high


def _rpc(row):
    _require(type(row["method"]) is str and row["method"] in _METHODS and _integer(row["code"], 0, 16))
    return row["method"], row["code"]


def _group(batches, parents):
    _require(type(batches) is list and 1 <= len(batches) <= 512)
    unique = {}
    for batch in batches:
        _require(type(batch) is list and len(batch) <= 512)
        for row in batch:
            _require(type(row) is dict and type(row.get("method")) is str)
            http = row["method"] == _HTTP
            _require(row.keys() == (_SPAN | {"bytes"} if http else _SPAN))
            _require(all(_integer(row[k]) for k in ("id", "parent")) and row["parent"] != row["id"])
            _require(all(_integer(row[k], 0, _HOUR) for k in ("start_ns", "end_ns")))
            if http:
                _require(_integer(row["code"], 200, 200) and _integer(row["bytes"], 1, 2**20))
            else:
                _rpc(row)
            _require(unique.setdefault(row["id"], row) == row and len(unique) <= 4096)
    _require(not set(parents).intersection(unique))
    http = {}
    children = {}
    for row in unique.values():
        if row["method"] == _HTTP:
            _require(row["parent"] not in http)
            http[row["parent"]] = row
        else:
            children.setdefault(row["parent"], []).append(row)
    _require(set(http) == set(parents) and set(children) <= {row["id"] for row in http.values()})
    return [(http[p], children.get(http[p]["id"], [])) for p in parents]


def _timing(page, calls, ticket):
    # A tie cannot justify an order, even for two events from the same worker.
    a, b = page["start_ns"], page["end_ns"]
    if a > b or any(not a <= c["start_ns"] <= c["end_ns"] <= b for c in calls):
        return "clock_conflict"
    if not calls:
        return "no_calls"
    if ticket is not None:
        by_id = {c["id"]: c for c in calls}
        latest_start = 0
        for receipt in ticket["received"]:
            span = by_id[receipt["id"]]
            if span["end_ns"] < latest_start:
                return "clock_conflict"
            latest_start = max(latest_start, span["start_ns"])
    if any(c["start_ns"] == c["end_ns"] for c in calls):
        return "unresolved"
    ordered = sorted(calls, key=lambda c: c["start_ns"])
    if any(x["end_ns"] > y["start_ns"] for x, y in pairwise(ordered)):
        return "overlap"
    return "ordered"


def _received(rows):
    # The server-side observation sequence and the expected product position
    # are separate facts. Do not derive either one from a span alias.
    _require(type(rows) is list and len(_BEFORE) + 1 <= len(rows) <= 11)
    count = len(rows) - len(_BEFORE) - 1
    methods = (*_BEFORE, *([_GET] * count), _AD)
    expected = {}
    for pos, (method, row) in enumerate(zip(methods, rows, strict=True)):
        detail = len(_BEFORE) <= pos < len(rows) - 1
        _require(
            type(row) is dict
            and row.keys() == ({"id", "method", "code", "detail"} if detail else {"id", "method", "code"})
        )
        _require(_integer(row["id"]) and row["id"] not in expected and row["method"] == method)
        if detail:
            _require(_integer(row["detail"]) and row["detail"] == pos - len(_BEFORE) + 1)
        if row["code"]:
            _require(pos == len(rows) - 2)
        expected[row["id"]] = _rpc(row)
    return expected


def _verify(page, calls, receipt):
    _require(type(receipt) is dict and receipt.keys() == {"parent", "http", "cards", "bytes", "received"})
    _require(
        _integer(receipt["http"], 200, 200)
        and _integer(receipt["bytes"], 1, 2**20)
        and _integer(receipt["cards"], 0, 4)
    )
    expected = _received(receipt["received"])
    seen = {c["id"]: _rpc(c) for c in calls}
    if page["bytes"] != receipt["bytes"] or not seen.items() <= expected.items():
        return "conflict", None
    if len(seen) != len(expected):
        return "missing", None
    failed = receipt["received"][-2]
    return "matched", failed.get("detail") if failed["code"] else None


def review(batches, parents, *, receipts=None):
    """Return observations in caller order. Failure to establish coverage stays explicit."""
    _require(type(parents) is list and 1 <= len(parents) <= 128 and all(_integer(p) for p in parents))
    _require(len(set(parents)) == len(parents))
    groups = _group(batches, parents)
    tickets = {}
    if receipts is not None:
        _require(type(receipts) is list and len(receipts) == len(parents))
        for r in receipts:
            _require(type(r) is dict and _integer(r.get("parent")))
            tickets[r["parent"]] = r
        _require(set(tickets) == set(parents))
    result = []
    identities = {*parents, *(page["id"] for page, _ in groups)}
    for page, calls in groups:
        state, attempt = "unverified", None
        if tickets:
            ticket = tickets[page["parent"]]
            state, attempt = _verify(page, calls, ticket)
            for rpc in ticket["received"]:
                _require(rpc["id"] not in identities)
                identities.add(rpc["id"])
        if state in ("conflict", "missing"):
            result.append({"receipt": state, "observed": len(calls)})
            continue
        errors = sorted((c["method"].split("/")[1], c["code"]) for c in calls if c["code"])
        result.append(
            {
                "receipt": state,
                "observed": len(calls),
                "seen_errors": [{"method": method, "code": code} for method, code in errors],
                "confirmed_detail_attempt": attempt,
                "zero_width": sum(c["start_ns"] == c["end_ns"] for c in calls),
                "timing": _timing(page, calls, tickets.get(page["parent"])),
            }
        )
    return result
