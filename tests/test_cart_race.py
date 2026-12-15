"""Synthetic traces only. No build, live cart, model or local logs are needed."""

from hashlib import sha256

import pytest

from experiments.business import cart_race as race


def test_all_interleavings_have_independent_order_and_cart_counts():
    # Start with two items and add one. Group by (paid, first cart read, last read).
    outcomes = {
        (3, 0, 0): ["ABCDE"],
        (2, 0, 0): ["ACBDE", "CABDE"],
        (2, 3, 3): ["ACDBE", "CADBE"],
        (2, 0, 3): ["ACDEB", "CADEB"],
        (2, 1, 1): ["CDABE"],
        (2, 0, 1): ["CDAEB", "CDEAB"],
    }
    expected = {name: counts for counts, names in outcomes.items() for name in names}
    schedules = list(race.schedules())
    assert len(schedules) == len(set(schedules)) == 10
    assert {name: race._model(name, 2, 1)[1:] for name in schedules} == expected
    assert race._model("serial", 2, 1)[1:] == (2, 0, 1)
    # A genuine request for three gives the same page counts as a stale two plus one.
    larger = race._model("larger", 2, 3)
    stale = race._model("ACDEB", 2, 1)
    assert larger[1:] == stale[1:] and larger[0] != stale[0]


def test_same_cart_result_needs_matching_session_versions_and_add_snapshot():
    key = sha256(b"local").hexdigest().upper()
    observations = [
        ("get", "read", 0, 0, 0),
        ("add", "read", 0, 0, 2),
        ("add", "write", 1, 2, 2),
        ("get", "read", 1, 2, 0),
        ("add", "read", 1, 2, 1),  # Still open when checkout reads and clears.
        ("get", "read", 1, 2, 0),
        ("empty", "write", 2, 0, 0),
        ("get", "read", 2, 0, 0),
        ("add", "write", 3, 3, 1),
        ("get", "read", 3, 3, 0),
    ]
    rows = [
        {
            "op": op,
            "action": act,
            "version": v,
            "lines": int(q > 0),
            "quantity": q,
            "delta": d,
            "correlation": key,
        }
        for op, act, v, q, d in observations
    ]
    trace = race._storage(rows, "local", "ACDEB", 2, 1)
    assert [r["quantity"] for r in trace] == [0, 0, 2, 2, 2, 2, 0, 0, 3, 3]
    assert all("correlation" not in r for r in trace)
    with pytest.raises(ValueError):
        race._storage(rows, "local", "CADEB", 2, 1)  # Same visible counts but reads swapped.
    for index, edit in [(4, {"correlation": "other"}), (7, {"version": 1}), (8, {"quantity": 1})]:
        changed = rows.copy()
        changed[index] = {**rows[index], **edit}
        with pytest.raises(ValueError):
            race._storage(changed, "local", "ACDEB", 2, 1)


def _request(number, *, add=None, checkout=False):
    route = ("POST", "/cart/checkout") if checkout else ("POST" if add else "GET", "/cart")
    base = {
        "session": "local",
        "http.req.id": str(number),
        "http.req.method": route[0],
        "http.req.path": route[1],
    }
    if checkout:
        events = [{"message": "placing order"}, {"message": "order placed"}]
    elif add:
        events = [{"message": "adding to cart", "product": race.DEFAULT_PRODUCT, "quantity": add}]
    else:
        events = [{"message": "view user cart"}]
    events.append({"message": "request complete", "http.resp.status": 302 if add else 200})
    return [{**base, "message": "request started"}, *({**base, **event} for event in events)]


def test_frontend_checks_overlap_at_the_add_and_request_boundaries():
    before = _request(1) + _request(2, add=2) + _request(3)
    add = _request(4, add=1)
    order = _request(5, checkout=True)
    read = _request(6)
    serial = before + order + read + add + _request(7)
    overlap = before + add[:2] + order + read + add[2:] + _request(7)
    assert race._front(serial, "local", False, 2, 1)["added"] == [2, 1]
    assert race._front(overlap, "local", True, 2, 1)["sequence"][-8:] == [4, 5, -5, 6, -6, -4, 7, -7]
    for middle in (
        add + order + read,  # Response before checkout, despite the expected start order.
        add[:1] + order + read + add[1:],  # Add handler too late to have reached the gate.
        _request(4, add=3)[:2] + order + read + add[2:],  # Larger request explains the same final cart.
    ):
        with pytest.raises(ValueError):
            race._front(before + middle + _request(7), "local", True, 2, 1)


def _rpc_rows():
    def cart(method, **extra):
        return dict(method="cartservice." + method, status="OK", session=37, **extra)

    return [
        cart("GetCart", lines=0),
        cart("AddItem"),
        cart("GetCart", lines=1),
        cart("GetCart", lines=1),
        {"kind": "charge", "currency": "USD", "units": 12, "nanos": 340_000_000},
        {"method": "paymentservice.Charge", "status": "OK"},
        cart("EmptyCart"),
        {"kind": "order_unit", "currency": "USD", "units": 5, "nanos": 170_000_000},
        {"kind": "order_quantity", "quantity": 2},
        {"kind": "order_shipping", "currency": "USD", "units": 2, "nanos": 0},
        {"method": "emailservice.SendOrderConfirmation", "status": "OK"},
        cart("GetCart", lines=0),
        cart("AddItem"),
        cart("GetCart", lines=1),
    ]


def test_rpc_requires_one_session_and_matching_order_quantity_and_charge():
    rows = _rpc_rows()
    used = set()
    rpc = race._rpc(rows, used, 2, 0, 3)
    assert len(rpc) == 10 and all("session" not in r for r in rpc) and used == {37}
    with pytest.raises(ValueError):
        race._rpc(rows, used, 2, 0, 3)
    for index, edit in [
        (12, {"session": 38}),
        (11, {"lines": 1}),
        (8, {"quantity": 3}),
        (4, {"nanos": 350_000_000}),
        (4, {"units": 11, "nanos": 1_340_000_000}),
    ]:
        changed = _rpc_rows()
        changed[index].update(edit)
        with pytest.raises(ValueError):
            race._rpc(changed, set(), 2, 0, 3)


@pytest.mark.parametrize(("event", "position"), [(4, 5), (8, 6), (8, 10)])
def test_rpc_totals_cannot_compensate_for_misordered_evidence(event, position):
    rows = _rpc_rows()
    rows.insert(position, rows.pop(event))
    with pytest.raises(ValueError):
        race._rpc(rows, set(), 2, 0, 3)
