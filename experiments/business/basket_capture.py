"""Validate the anonymous checkout-baskets-v1 matrix without running its producer."""

from __future__ import annotations

_HEADER = {
    "schema": "checkout-baskets-v1",
    "upstream": "cd1cb59f6fce3e2ccf08be7cea743e3784932d73",
    "locustfile_sha256": "476beb8b4e8ab5fe46d511515cd915b27ef3c7e1d818d482c2301ac2813dd9f3",
    "requirements_sha256": "b444519b7d6792f9e15d7efe81a6c158e400a21df1432fa327b20aa10e07d1a5",
}
_STARTS = ((0, 0), (2, 0), (0, 2))
_FAILURES = ("before_write", "after_write", "view_failure")
_MATRIX = tuple((start, case) for start in _STARTS for case in _FAILURES)
_PRODUCT = ("GET", "/product", 200)
_CHECKOUT = ("POST", "/cart/checkout", 200)
_CLIENT = (_PRODUCT, ("POST", "/cart", 500), _CHECKOUT)
_Basket = tuple[int, int]
_History = tuple[str, _Basket, bool, _Basket, int]


def _record(row, fixed, other=()):
    """Require precisely the specified keys and type-sensitive fixed scalars."""
    if type(row) is not dict or row.keys() != fixed.keys() | set(other):
        raise ValueError("unexpected capture fields")
    for key, expected in fixed.items():
        if type(row[key]) is not type(expected) or row[key] != expected:
            raise ValueError("unexpected capture value")


def _array(value, size):
    if type(value) is not list or len(value) != size:
        raise ValueError("invalid capture sequence")


def _basket(value) -> _Basket:
    _array(value, 2)
    if any(type(n) is not int or n < 0 for n in value):
        raise ValueError("invalid item quantities")
    return value[0], value[1]


def _duration(ms):
    if type(ms) not in (float, int) or not 0 <= ms < 30_000:
        raise ValueError("invalid duration")
    return ms


def _http(rows, expected, *, client=False):
    _array(rows, len(expected))
    elapsed = 0
    for row, (method, route, status) in zip(rows, expected):
        fields = {"method": method, "route": route, "status": status}
        if client:
            fields["error"] = status >= 400
        _record(row, fields, ("ms",))
        if not client and type(row["ms"]) is not int:
            raise ValueError("expected whole frontend milliseconds")
        elapsed += _duration(row["ms"])
    return elapsed


def _trial(row, repeats):
    _record(
        row,
        {
            "policy": "as_is",
            "task": "checkout",
            "submitted": True,
            "remaining_units": 0,
        },
        ("round", "case", "before", "client", "frontend", "cart", "order", "total_ms"),
    )
    number, case, before = row["round"], row["case"], _basket(row["before"])
    if type(number) is not int or not 1 <= number <= repeats:
        raise ValueError("invalid trial round")
    if type(case) is not str or (before, case) not in _MATRIX:
        raise ValueError("unknown matrix cell")

    # Locust reports the entire redirect chain under the originating POST.
    # The task sends its three client requests serially, with rounded timings.
    if _http(row["client"], _CLIENT, client=True) > _duration(row["total_ms"]) + 1:
        raise ValueError("client requests exceed task duration")
    redirected = case == "view_failure"
    frontend = (
        (_PRODUCT, ("POST", "/cart", 302), ("GET", "/cart", 500), _CHECKOUT)
        if redirected
        else _CLIENT
    )
    _http(row["frontend"], frontend)

    # Cart RPCs count distinct lines, whereas the receipt counts individual units.
    added = case != "before_write"
    order = (before[0] + (2 if added else 0), before[1])
    cart = [("GetCart", sum(n > 0 for n in before))]
    if added:
        cart.append(("AddItem", None))
    cart.extend([("GetCart", sum(n > 0 for n in order)), ("EmptyCart", None)])
    _array(row["cart"], len(cart))
    for event, (method, lines) in zip(row["cart"], cart):
        _record(event, {"method": method, "lines": lines})

    cents = 200 + 517 * sum(order)
    _record(row["order"], {"shipping_cents": 200, "charge_cents": cents}, ("items",))
    if _basket(row["order"]["items"]) != order:
        raise ValueError("receipt inconsistent with basket")
    history = ("GET" if redirected else "POST", before, added, order, cents)
    return number, (before, case), history


def validated(capture) -> tuple[_History, ...]:
    """Collapse equivalent rounds in a fixed order by starting basket, then failure.

    Indices 0..2 start empty, 3..5 start with two A, 6..8 start with two B.
    Each group has POST before write, POST after write, then GET after redirect.
    """
    _record(capture, _HEADER, ("repeats", "trials"))
    repeats = capture["repeats"]
    if type(repeats) is not int or not 1 <= repeats <= 10:
        raise ValueError("invalid repeat count")
    _array(capture["trials"], repeats * len(_MATRIX))
    rounds = [{} for _ in range(repeats)]
    for row in capture["trials"]:
        number, cell, history = _trial(row, repeats)
        group = rounds[number - 1]
        if cell in group:
            raise ValueError("duplicate trial in round")
        group[cell] = history
    first = rounds[0]
    if first.keys() != set(_MATRIX) or any(group != first for group in rounds[1:]):
        raise ValueError("incomplete or inconsistent matrix")
    return tuple(first[cell] for cell in _MATRIX)
