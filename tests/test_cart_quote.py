"""Independent controls for the GET /cart error chain. No server or checked-out source needed."""

import json
from copy import deepcopy

import pytest

from experiments.business import cart_quote as experiment
from triage.cart_quote import identify

QUOTE = "failed to get shipping quote: "
CONVERT = "failed to convert currency for shipping cost: "
CART = "could not retrieve cart: "
PRIVATE = "synthetic-detail-never-export"
RPC = "rpc error: code = Unavailable desc = "
ERROR = RPC + PRIVATE
UNIMPLEMENTED = "rpc error: code = Unimplemented desc = " + PRIVATE


def _case(name, text, count, *, warn=False, handled=True):
    methods = ("GetSupportedCurrencies", "GetCart", "ListRecommendations", "GetQuote", "Convert")
    rpcs = [{"method": method, "status": "OK"} for method in methods[:count]]
    if warn:
        rpcs[2]["status"] = "Unavailable"
    if text:
        rpcs[-1]["status"] = "Unimplemented" if text.endswith(UNIMPLEMENTED) else "Unavailable"
    return {
        "case": name,
        "http": 500 if text else 200,
        "warning": warn,
        "quote_handled": handled,
        "error": text,
        "rpcs": rpcs,
    }


def _inputs():
    return [
        _case("ok", "", 5),
        _case("recommendation_error", "", 5, warn=True),
        _case("cart_error", CART + ERROR, 2, handled=False),
        _case("quote_error", QUOTE + ERROR, 4),
        _case("convert_error", QUOTE + CONVERT + ERROR, 5),
        _case("quote_echo", QUOTE + RPC + CONVERT + PRIVATE, 4),
        _case("quote_early", QUOTE + UNIMPLEMENTED, 4, handled=False),
        _case("quote_handler", QUOTE + UNIMPLEMENTED, 4),
    ]


def test_identical_client_records_with_opposite_handler_results(monkeypatch):
    inputs = _inputs()
    before = deepcopy(inputs)
    monkeypatch.setattr(experiment, "capture", lambda source: inputs)
    result = experiment.run(None, repeats=2)
    assert inputs == before and PRIVATE not in json.dumps(result)
    assert result["synthetic"] and len(result["cases"]) == 8
    cases = result["cases"]
    assert cases["ok"]["identified"] is cases["recommendation_error"]["identified"] is None
    assert cases["recommendation_error"]["warning"]
    early, inside = [cases[key] for key in result["same_client_evidence"]]
    assert not early["quote_handled"] and inside["quote_handled"]
    assert early | {"quote_handled": True} == inside
    assert early["identified"] == {"rpc": "shippingservice.GetQuote", "code": "Unimplemented"}
    assert cases["quote_echo"]["identified"] == cases["quote_error"]["identified"]
    assert cases["convert_error"]["identified"] == {"rpc": "currencyservice.Convert", "code": "Unavailable"}
    assert cases["cart_error"]["identified"]["rpc"] == "cartservice.GetCart"


@pytest.mark.parametrize(
    "reason,expected",
    [
        (QUOTE + RPC + CONVERT + ERROR, "shippingservice.GetQuote"),
        (QUOTE + CONVERT + RPC + CART + ERROR, "currencyservice.Convert"),
        (CART + RPC + QUOTE + ERROR, "cartservice.GetCart"),
    ],
)
def test_remote_descriptions_cannot_override_local_wrapper_order(reason, expected):
    assert identify("GET", "/cart", 500, reason) == {"rpc": expected, "code": "Unavailable"}


@pytest.mark.parametrize(
    "reason",
    [
        None,
        [],
        "",
        ERROR,
        QUOTE,
        CONVERT + ERROR,
        QUOTE + CONVERT + "timeout",
        "other: " + QUOTE + ERROR,
        QUOTE + QUOTE + ERROR,
        QUOTE + CONVERT + CONVERT + ERROR,
        QUOTE + ERROR + "\n",
        QUOTE + ERROR + "\u2028" + CART + ERROR,
        QUOTE + RPC,
        QUOTE + RPC + "  ",
        QUOTE + RPC + "x" * 9000,
        QUOTE + ERROR.replace("Unavailable", "OK"),
        QUOTE + ERROR.replace("Unavailable", "Unavailable2"),
    ],
)
def test_unrecognized_or_partial_wrappers_are_not_service_evidence(reason):
    assert identify("GET", "/cart", 500, reason) is None


@pytest.mark.parametrize(
    "method,path,status",
    [
        ("POST", "/cart", 500),
        ("GET", "/cart/checkout", 500),
        ("GET", "/", 500),
        ("GET", "/cart", 500.0),
        ("GET", "/cart", "500"),
        ("GET", "/cart", 200),
        ("GET", "/cart", 503),
    ],
)
def test_exact_method_path_and_status_required(method, path, status):
    assert identify(method, path, status, QUOTE + ERROR) is None


@pytest.mark.parametrize(
    "change", ["order", "warning", "handler", "code", "rpc", "missing", "identity", "more", "opaque"]
)
def test_never_score_an_unchecked_experiment(change):
    rows = _inputs()
    if change == "order":
        rows.reverse()
    elif change == "warning":
        rows[1]["warning"] = 1
    elif change == "handler":
        rows[-1]["quote_handled"] = False
    elif change == "code":
        rows[-1]["rpcs"][-1]["status"] = "Unavailable"
    elif change == "rpc":
        rows[3]["error"] = QUOTE + CONVERT + ERROR
    elif change == "missing":
        rows.pop(0)
    elif change == "identity":
        rows[-1]["error"] += "different"
    elif change == "more":
        rows[-1]["session"] = PRIVATE
    elif change == "opaque":
        rows[5]["error"] = rows[3]["error"]
    with pytest.raises(ValueError):
        experiment.measure(rows)


def test_checkout_is_verified_on_every_repeat(monkeypatch, tmp_path):
    rows = _inputs()
    other = deepcopy(rows)
    other[3]["error"] += "changed"
    source = iter([rows, other])
    monkeypatch.setattr(experiment, "capture", lambda _: next(source))
    out = tmp_path / "out.json"
    args = ["--source", str(tmp_path), "--out", str(out), "--repeats", "2"]
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert not out.exists()
    monkeypatch.setattr(experiment, "capture", lambda _: rows)
    assert experiment.main(args) == 0
    saved = out.read_bytes()
    assert PRIVATE.encode() not in saved
    with pytest.raises(SystemExit):
        experiment.main(args)
    assert out.read_bytes() == saved
