"""Synthetic route counts for the exclusion shortlist."""

import pytest

from scripts.exclusion_spectra import SERVICES, rank

FRONT = "frontend"
CART = "cartservice"
REDIS = "redis-cart"
CURRENCY = "currencyservice"
CATALOG = "productcatalogservice"
REC = "recommendationservice"
AD = "adservice"
SHIP = "shippingservice"
CHECKOUT = "checkoutservice"
PAY = "paymentservice"
EMAIL = "emailservice"
ZERO = (0, 0)
FAST = (1, 0)
SLOW = (0, 1)
MIX = (1, 1)


def sample(h=ZERO, p=ZERO, c=ZERO, o=ZERO):
    return {"H": h, "P": p, "C": c, "O": o}


def test_services():
    assert type(SERVICES) is frozenset
    assert SERVICES == {
        FRONT,
        CART,
        REDIS,
        CURRENCY,
        CATALOG,
        REC,
        AD,
        SHIP,
        CHECKOUT,
        PAY,
        EMAIL,
    }


@pytest.mark.parametrize(
    ("counts", "names", "method", "reason"),
    [
        (sample(), (), "all", "baseline"),
        (sample(), (PAY, AD), "all", "baseline"),
        (sample(), (), "operation", "shortlist"),
        (sample(), (PAY,), "slow_only", "shortlist"),
        (sample(), (PAY, AD), "operation", "routes"),
        (sample(p=MIX), (PAY, AD), "service", "routes"),
        (sample(FAST, FAST), (PAY, EMAIL), "reduced", "contrast"),
        (sample(SLOW, SLOW), (PAY, EMAIL), "operation", "contrast"),
        (sample(FAST, SLOW), (PAY, EMAIL), "operation", "unseen"),
        (sample(FAST, SLOW), (AD, REC, PAY), "slow_only", "unseen"),
        (sample(c=FAST, o=SLOW), (PAY, CATALOG), "reduced", "unseen"),
        (sample(FAST, SLOW), (FRONT, CATALOG), "service", "same"),
        (sample(FAST, SLOW), (FRONT, CART), "operation", "same"),
        (sample(p=FAST, c=SLOW), (REC, CATALOG), "operation", "same"),
        (sample(FAST, o=SLOW), (SHIP, PAY), "operation", "same"),
        (sample(FAST, c=SLOW, o=FAST), (EMAIL, PAY), "slow_only", "same"),
        (sample(FAST, c=SLOW, o=FAST), (PAY, AD), "service", "empty"),
        (sample(MIX, o=SLOW), (AD, FRONT), "slow_only", "empty"),
        (sample(SLOW, c=FAST, o=SLOW), (PAY, AD), "slow_only", "tie"),
        (sample(MIX, o=MIX), (AD, PAY), "operation", "tie"),
    ],
)
def test_fallback_order(counts, names, method, reason):
    assert rank(counts, names, method) == (tuple(sorted(names)), reason)


def test_service_and_operation_shortlists():
    counts = sample((100, 0), (0, 9), SLOW, SLOW)
    names = (SHIP, PAY, CURRENCY, CATALOG)
    assert rank(counts, names, "all") == (tuple(sorted(names)), "baseline")
    assert rank(counts, names, "slow_only") == ((PAY, SHIP), "ranked")
    assert rank(counts, names, "service") == ((SHIP,), "ranked")
    assert rank(counts, names, "operation") == ((CATALOG,), "ranked")
    assert rank(counts, names, "reduced") == ((CATALOG,), "ranked")


def test_only_order_is_slow():
    counts = sample(FAST, FAST, FAST, SLOW)
    names = tuple(sorted(SERVICES, reverse=True))
    orders = {PAY, CHECKOUT, EMAIL}
    for method in ("service", "slow_only"):
        assert rank(counts, names, method) == (tuple(sorted(orders)), "ranked")
    for method in ("operation", "reduced"):
        winners = orders | {CART, REDIS, SHIP}
        assert rank(counts, names, method) == (tuple(sorted(winners)), "ranked")


def test_catalog_listing_includes_nested_calls_until_reduced():
    counts = sample((100, 0), FAST, (0, 5), (0, 5))
    assert rank(counts, (CATALOG, CURRENCY), "operation") == ((CATALOG,), "ranked")
    assert rank(counts, (CATALOG, CURRENCY), "reduced") == ((CURRENCY,), "ranked")
    counts = sample(SLOW, FAST, FAST, FAST)
    # A separate H-only ListProducts mask would beat the all-route baseline.
    assert rank(counts, (CATALOG, FRONT), "operation") == ((FRONT, CATALOG), "tie")
    assert rank(counts, (CATALOG, FRONT), "reduced") == ((CATALOG,), "ranked")


def test_service_union_counts_each_request_once_and_slow_only_uses_services():
    counts = sample(FAST, c=FAST, o=SLOW)
    assert rank(counts, (CART, CATALOG, FRONT, REDIS, CURRENCY), "service")[1] == "same"
    assert rank(counts, (SHIP, CART, CATALOG), "slow_only")[1] == "empty"
    assert rank(counts, (SHIP, CART, CATALOG), "operation") == ((CART, SHIP), "ranked")


def test_squared_ochiai_and_exact_arithmetic():
    # Discounting the shared denominator, 3**2 / 4 beats 2**2 / 2.
    assert rank(sample((1, 3), o=(0, 2)), (PAY, AD), "service") == ((AD,), "ranked")
    n = 10**20
    counts = sample((0, n), c=FAST, o=(0, n + 1))
    assert rank(counts, (AD, PAY), "operation") == ((PAY,), "ranked")


@pytest.mark.parametrize(
    "counts",
    [
        None,
        list(sample().items()),
        {"H": ZERO, "P": ZERO, "C": ZERO},
        dict(sample(), X=ZERO),
        sample([1, 2]),
        sample((1,)),
        sample((1, 2, 3)),
        sample((False, 0)),
        sample((0, True)),
        sample((-1, 1)),
        sample((1, -1)),
        sample((0, 1.0)),
        sample(("1", 0)),
    ],
)
def test_validate_counts_before_fallback(counts):
    with pytest.raises(ValueError):
        rank(counts, (), "all")


@pytest.mark.parametrize("names", [[AD], (AD, AD), ("unknown",), ([],), AD, None])
def test_validate_names_before_fallback(names):
    with pytest.raises(ValueError):
        rank(sample(), names, "all")


@pytest.mark.parametrize("method", ["", "SERVICE", "slow", 0, [], None])
def test_validate_method_before_fallback(method):
    with pytest.raises(ValueError):
        rank(sample(), (), method)
