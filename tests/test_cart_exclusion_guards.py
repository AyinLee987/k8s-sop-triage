"""Only fixed cart error prefixes and literal exclusions are available before a log call."""

import json
from copy import deepcopy

import pytest

_CART = "cartservice.GetCart"
_QUOTE = "shippingservice.GetQuote"
_CONVERT = "currencyservice.Convert"


def params(exclude="health|ping"):
    """A fresh synthetic seven-argument frontend request with no log data."""
    return {
        "namespace": "boutique",
        "pod_name": "frontend-opaque-1",
        "start_time": "-60",
        "end_time": None,
        "filter": "private-text",
        "exclude_filter": exclude,
        "limit": 10,
    }


def _inspect(args):
    from triage.cart_exclusion import inspect

    before = deepcopy(args)
    result = inspect(args)
    assert args == before
    return result


@pytest.mark.parametrize(
    "exclude,blocked",
    [
        ("health|ping", [_QUOTE, _CONVERT]),
        ("PING", [_QUOTE, _CONVERT]),
        ("pInG qUoTe:", [_QUOTE, _CONVERT]),
        ("ping cost:", [_CONVERT]),
        ("retrieve CART:", [_CART]),
        ("ConVert|CART:|ping|PING", [_CART, _QUOTE, _CONVERT]),
        ('"GET /probe_1-2:"|piNg', [_QUOTE, _CONVERT]),
        ("x" * 1019 + "|ping", [_QUOTE, _CONVERT]),
    ],
)
def test_literal_substrings_match_nested_wrappers_once_in_rpc_order(exclude, blocked):
    result = _inspect(params(exclude))
    assert isinstance(result, dict) and result["blocked"] == blocked


@pytest.mark.parametrize(
    "exclude",
    [None, "", "health", "pings", "pinging", "pingx", " ping", '"ping"', "/ping", "ping quoteX", "ship ping"],
)
def test_near_misses_are_not_trimmed_unquoted_or_rewritten(exclude):
    assert _inspect(params(exclude)) is None


@pytest.mark.parametrize(
    "exclude",
    [
        "|ping",
        "ping|",
        "health||ping",
        "ping|^health$",
        "ping|health.*",
        r"ping|health\s",
        "ping|[abc]",
        "ping|(health)",
        "ping|(?i)health",
        "ping|health?",
        "ping|health+",
        "ping|health{2}",
        "ping|health\n",
        "health\r|ping",
        "ping|\thealth",
        "ping|\u2028health",
        "ping|é",
        "ping|" + "x" * 1020,
        "x" * 1020 + "|ping",
    ],
)
def test_one_unsupported_branch_invalidates_the_entire_filter(exclude):
    assert _inspect(params(exclude)) is None


@pytest.mark.parametrize(
    "pod",
    [
        None,
        "",
        "shippingservice-opaque-1",
        "notfrontend-opaque-1",
        "frontendx-opaque-1",
        "frontend-opaque-1,frontend-opaque-2",
        "frontend-opaque-1 frontend-opaque-2",
        "frontend-opaque-1\n",
        "frontend-*",
        "frontend-opaque-1/sidecar",
        ["frontend-opaque-1"],
    ],
)
def test_requires_one_frontend_pod_name(pod):
    assert _inspect({**params(), "pod_name": pod}) is None


@pytest.mark.parametrize("key", tuple(params()))
def test_all_seven_arguments_must_be_present(key):
    args = params()
    del args[key]
    assert _inspect(args) is None


@pytest.mark.parametrize(
    "change",
    [
        {"namespace": "elsewhere"},
        {"namespace": None},
        {"limit": True},
        {"limit": 0},
        {"limit": -1},
        {"limit": 10.0},
        {"limit": "10"},
        {"start_time": -60},
        {"end_time": False},
        {"filter": {}},
        {"exclude_filter": ["ping"]},
        {"exclude_filter": True},
        {"container": "other"},
    ],
)
def test_reject_unverified_scope_types_or_extra_arguments(change):
    assert _inspect({**params(), **change}) is None


@pytest.mark.parametrize("args", [None, [], "ping", {}])
def test_missing_or_malformed_request(args):
    assert _inspect(args) is None


def test_does_not_echo_the_request_or_a_private_filter_branch():
    args = params("private-exclusion|hEaLtH|piNg")
    result = _inspect(args)
    assert result["blocked"] == [_QUOTE, _CONVERT]
    text = json.dumps(result).lower()
    for private in (
        args["pod_name"],
        args["filter"],
        args["exclude_filter"],
        "private-exclusion",
        "health",
        "-60",
    ):
        assert private.lower() not in text
