"""Synthetic, anonymous checkout-baskets-v1 fixtures and integrity checks."""

from copy import deepcopy

import pytest

from experiments.business.basket_capture import validated

EXPECTED = (
    ("POST", (0, 0), False, (0, 0), 200),
    ("POST", (0, 0), True, (2, 0), 1234),
    ("GET", (0, 0), True, (2, 0), 1234),
    ("POST", (2, 0), False, (2, 0), 1234),
    ("POST", (2, 0), True, (4, 0), 2268),
    ("GET", (2, 0), True, (4, 0), 2268),
    ("POST", (0, 2), False, (0, 2), 1234),
    ("POST", (0, 2), True, (2, 2), 2268),
    ("GET", (0, 2), True, (2, 2), 2268),
)


def capture():
    """Return a fresh, valid single round for offline analysis tests."""
    trials = []
    for i, (hop, before, added, items, charge) in enumerate(EXPECTED):
        client = [
            {
                "method": "GET",
                "route": "/product",
                "status": 200,
                "ms": 2.1,
                "error": False,
            },
            {
                "method": "POST",
                "route": "/cart",
                "status": 500,
                "ms": 5.1,
                "error": True,
            },
            {
                "method": "POST",
                "route": "/cart/checkout",
                "status": 200,
                "ms": 4.2,
                "error": False,
            },
        ]
        front = [{"method": "GET", "route": "/product", "status": 200, "ms": 1}]
        if hop == "GET":
            front.append({"method": "POST", "route": "/cart", "status": 302, "ms": 3})
        front.extend(
            [
                {"method": hop, "route": "/cart", "status": 500, "ms": 1},
                {"method": "POST", "route": "/cart/checkout", "status": 200, "ms": 3},
            ]
        )
        cart = [{"method": "GetCart", "lines": 0 if i < 3 else 1}]
        if added:
            cart.append({"method": "AddItem", "lines": None})
        cart.extend(
            [
                {"method": "GetCart", "lines": (0, 1, 1, 1, 1, 1, 1, 2, 2)[i]},
                {"method": "EmptyCart", "lines": None},
            ]
        )
        trials.append(
            {
                "round": 1,
                "case": ("before_write", "after_write", "view_failure")[i % 3],
                "policy": "as_is",
                "before": list(before),
                "task": "checkout",
                "client": client,
                "frontend": front,
                "cart": cart,
                "total_ms": 12.0,
                "submitted": True,
                "order": {
                    "items": list(items),
                    "shipping_cents": 200,
                    "charge_cents": charge,
                },
                "remaining_units": 0,
            }
        )
    return {
        "schema": "checkout-baskets-v1",
        "upstream": "cd1cb59f6fce3e2ccf08be7cea743e3784932d73",
        "locustfile_sha256": "476beb8b4e8ab5fe46d511515cd915b27ef3c7e1d818d482c2301ac2813dd9f3",
        "requirements_sha256": "b444519b7d6792f9e15d7efe81a6c158e400a21df1432fa327b20aa10e07d1a5",
        "repeats": 1,
        "trials": trials,
    }


def _rounds(n):
    doc = capture()
    doc["repeats"] = n
    for number in range(2, n + 1):
        for row in reversed(capture()["trials"]):
            row["round"] = number
            row["client"][1]["ms"] += number
            row["total_ms"] += number
            doc["trials"].append(row)
    return doc


@pytest.mark.parametrize("n", [1, 2, 10])
def test_stable_history_indices_and_no_mutation(n):
    doc = _rounds(n)
    rows = doc["trials"]
    doc["trials"] = rows[1::2] + rows[::2][::-1]
    saved = deepcopy(doc)
    histories = validated(doc)
    assert histories == EXPECTED and len(set(histories)) == 9
    assert all(type(added) is bool for _, _, added, _, _ in histories)
    assert doc == saved


@pytest.mark.parametrize(
    "key", ["schema", "upstream", "locustfile_sha256", "requirements_sha256"]
)
def test_wrong_provenance(key):
    doc = capture()
    doc[key] += "x"
    with pytest.raises(ValueError):
        validated(doc)


@pytest.mark.parametrize("repeats", [0, 11, 1.0, True, None])
def test_repeat_count(repeats):
    doc = capture()
    doc["repeats"] = repeats
    with pytest.raises(ValueError):
        validated(doc)


@pytest.mark.parametrize(
    "change", ["omission", "duplicate", "cross_round", "disagreement"]
)
def test_exactly_one_per_cell_per_round(change):
    doc = _rounds(2)
    rows = doc["trials"]
    if change == "omission":
        rows.pop()
    elif change == "duplicate":
        rows[9] = deepcopy(rows[-1])
    elif change == "cross_round":
        # Still 18 rows, two of each cell overall and nine rows per round.
        rows[0]["round"], rows[9]["round"] = 2, 1
    else:
        rows[-1]["order"]["items"] = [2, 0]
    with pytest.raises(ValueError):
        validated(doc)


@pytest.mark.parametrize(
    "field", [None, "trial", "client", "frontend", "cart", "order"]
)
def test_all_keys_required_and_no_extra_metadata(field):
    doc = capture()
    trial = doc["trials"][0]
    obj = doc if field is None else trial if field == "trial" else trial[field]
    if isinstance(obj, list):
        obj = obj[0]
    for key in list(obj):
        value = obj.pop(key)
        with pytest.raises(ValueError):
            validated(doc)
        obj[key] = value
    obj["secret"] = "never-echo"
    with pytest.raises(ValueError) as exc:
        validated(doc)
    assert "never-echo" not in str(exc.value)


@pytest.mark.parametrize(
    ("path", "invalid"),
    [
        (("round",), True),
        (("round",), 0),
        (("round",), 2),
        (("before",), (0, 0)),
        (("before",), [0, False]),
        (("before",), [1, 0]),
        (("case",), "after_write"),
        (("case",), []),
        (("task",), "addToCart"),
        (("policy",), "reject_empty"),
        (("submitted",), 1),
        (("remaining_units",), False),
        (("remaining_units",), 1),
        (("order",), None),
        (("order", "items"), [0, 2]),
        (("order", "items"), [2.0, 0]),
        (("order", "shipping_cents"), 200.0),
        (("order", "charge_cents"), 1235),
        (("client",), {}),
        (("client", 1, "error"), 1),
        (("client", 1, "status"), 500.0),
        (("client", 1, "method"), "GET"),
        (("client", 1, "route"), "/product"),
        (("frontend", 1, "status"), 500),
        (("frontend", 2, "method"), "POST"),
        (("frontend", 2, "ms"), 0.5),
        (("cart", 0, "lines"), False),
        (("cart", 1, "lines"), 0),
        (("cart", 2, "lines"), 2),
        (("cart", 3, "method"), "GetCart"),
        (("total_ms",), 7),
    ],
)
def test_invalid_trial_fields(path, invalid):
    doc = capture()
    obj = doc["trials"][2]
    for key in path[:-1]:
        obj = obj[key]
    obj[path[-1]] = invalid
    with pytest.raises(ValueError):
        validated(doc)


@pytest.mark.parametrize("name", ["cart", "client", "frontend"])
def test_sequence_order(name):
    doc = capture()
    doc["trials"][2][name].reverse()
    with pytest.raises(ValueError):
        validated(doc)


@pytest.mark.parametrize(
    "value", [True, None, "1", -1, float("nan"), float("inf"), 30_000]
)
def test_duration_bounds(value):
    for key in ("total_ms", "client", "frontend"):
        doc = capture()
        row = doc["trials"][0]
        if key == "total_ms":
            row[key] = value
        else:
            row[key][0]["ms"] = value
        with pytest.raises(ValueError):
            validated(doc)
