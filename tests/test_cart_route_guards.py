"""Independent synthetic controls for TestCartQuoteRoute. No service or checkout is required."""

import json
from copy import deepcopy

import pytest

_DESCRIPTION = "unknown service hipstershop.ShippingService"
_ERROR = "failed to get shipping quote: rpc error: code = Unimplemented desc = " + _DESCRIPTION


def rows():
    """Return the five ordered observations, with independent RPC lists for every trial."""
    trials = (
        ("payment", "paymentservice", 0, 0),
        ("recommendation", "recommendationservice", 0, 0),
        ("interceptor", "shippingservice", 1, 0),
        ("handler", "shippingservice", 1, 1),
        ("ok", "shippingservice", 1, 1),
    )
    result = []
    for case, registered, intercepted, handled in trials:
        ok = case == "ok"
        methods = ("GetSupportedCurrencies", "GetCart", "ListRecommendations")
        rpcs = [{"method": method, "status": "OK"} for method in methods]
        rpcs.append({"method": "GetQuote", "status": "OK" if ok else "Unimplemented"})
        if ok:
            rpcs.append({"method": "Convert", "status": "OK"})
        result.append(
            {
                "case": case,
                "registered": registered,
                "tap": 1,
                "intercepted": intercepted,
                "handled": handled,
                "http": 200 if ok else 500,
                "warning": False,
                "error": "" if ok else _ERROR,
                "rpcs": rpcs,
            }
        )
    return result


def _measure(value):
    from experiments.business.cart_route import measure

    # Keep booleans distinct from 0/1, even when checking rejected input.
    before = repr(value)
    try:
        return measure(value)
    finally:
        assert repr(value) == before


def _reject(value):
    with pytest.raises(ValueError):
        _measure(value)


def test_exact_route_observations_return_no_raw_error_text():
    report = _measure(rows())
    assert isinstance(report, dict)
    text = json.dumps(report)
    for private in (
        "failed to get shipping quote",
        "rpc error:",
        "desc =",
        _DESCRIPTION,
        "hipstershop.ShippingService",
    ):
        assert private not in text


def test_requires_exactly_five_distinct_trials_in_capture_order():
    data = rows()
    for value in (None, {}, [], tuple(data), data[:-1], [*data, data[-1]], [*data[:4], None]):
        _reject(value)
    for i in range(4):
        wrong = rows()
        wrong[i], wrong[i + 1] = wrong[i + 1], wrong[i]
        _reject(wrong)
        wrong = rows()
        wrong[i + 1] = deepcopy(wrong[i])
        _reject(wrong)


@pytest.mark.parametrize("key", tuple(rows()[0]))
def test_every_row_field_is_required(key):
    data = rows()
    del data[1][key]
    _reject(data)


@pytest.mark.parametrize(
    "index,field,value",
    [
        (0, "case", "Payment"),
        (1, "case", []),
        (0, "registered", "recommendationservice"),
        (1, "registered", "paymentservice"),
        (3, "registered", "shippingservice:50051"),
        (0, "registered", None),
        (0, "tap", True),
        (1, "tap", 1.0),
        (2, "tap", "1"),
        (3, "intercepted", True),
        (0, "intercepted", 0.0),
        (1, "handled", False),
        (4, "handled", 1.0),
        (2, "warning", 0),
        (3, "warning", True),
        (4, "http", 200.0),
        (0, "http", 200),
        (4, "http", 500),
        (0, "error", None),
        (4, "error", _ERROR),
        (0, "rpcs", None),
        (1, "rpcs", {}),
        (2, "rpcs", tuple(rows()[2]["rpcs"])),
        (4, "quote_handled", True),
    ],
)
def test_case_metadata_types_and_exact_schema(index, field, value):
    data = rows()
    data[index][field] = value
    _reject(data)


@pytest.mark.parametrize(
    "index,tap,intercepted,handled",
    [
        (0, 0, 0, 0),
        (0, 1, 1, 0),
        (1, 1, 0, 1),
        (2, 1, 0, 0),
        (2, 1, 1, 1),
        (3, 1, 1, 0),
        (3, 0, 1, 1),
        (4, 2, 2, 2),
        (4, 1, -1, 1),
    ],
)
def test_dispatch_counts_are_bound_to_trial_and_registry(index, tap, intercepted, handled):
    data = rows()
    data[index].update(tap=tap, intercepted=intercepted, handled=handled)
    _reject(data)


@pytest.mark.parametrize(
    "error",
    [
        "",
        _DESCRIPTION,
        _ERROR + "\n",
        " " + _ERROR,
        _ERROR + ": synthetic detail",
        _ERROR.replace("Unimplemented", "Unavailable"),
        _ERROR.replace("ShippingService", "PaymentService"),
        _ERROR.replace("unknown service", "unknown method"),
        _ERROR.replace(_DESCRIPTION, "[redacted]"),
    ],
)
def test_consistent_but_rewritten_failures_are_rejected(error):
    data = rows()
    for row in data[:4]:
        row["error"] = error
    _reject(data)


def test_rpc_history_requires_complete_order_and_exact_status_per_method():
    for index in (0, 4):
        for position in range(len(rows()[index]["rpcs"])):
            data = rows()
            rpc = data[index]["rpcs"][position]
            rpc["status"] = "OK" if rpc["status"] != "OK" else "Unimplemented"
            _reject(data)
            data = rows()
            del data[index]["rpcs"][position]
            _reject(data)
        data = rows()
        calls = data[index]["rpcs"]
        calls[0], calls[1] = calls[1], calls[0]
        _reject(data)
    data = rows()
    data[0]["rpcs"].append({"method": "Convert", "status": "OK"})
    _reject(data)


@pytest.mark.parametrize(
    "rpc",
    [
        None,
        ["GetQuote", "Unimplemented"],
        {"method": "GetQuote"},
        {"status": "Unimplemented"},
        {"method": "GetQuote", "status": "Unimplemented", "peer": "shippingservice"},
        {"method": "/hipstershop.ShippingService/GetQuote", "status": "Unimplemented"},
        {"method": "GetQuote", "status": 12},
    ],
)
def test_rpc_record_schema_is_exact(rpc):
    data = rows()
    data[3]["rpcs"][-1] = rpc
    _reject(data)
