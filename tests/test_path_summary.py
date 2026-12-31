import pytest

from scripts import path_summary as p


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("hipstershop.A/B", "hipstershop.A/B"),
        ("/hipstershop.A/B", "hipstershop.A/B"),
        ("grpc.hipstershop.A/B", "hipstershop.A/B"),
        ("/grpc.hipstershop.A/B", "grpc.hipstershop.A/B"),
        ("grpc.A/B", "grpc.A/B"),
        ("//a/b", None),
        ("/a/b/c", None),
        ("name", None),
        ("name/", None),
        ("a/b\n", None),
        (None, None),
    ],
)
def test_name(raw, expected):
    assert p.operation(raw) == expected
    assert p.operation(raw, True) == (raw if expected else None)


def test_thresholds():
    assert p.asymmetric([50000, 100000], [20000, 10000])
    assert not p.asymmetric([50001, 100001], [20000, 10000])
    assert not p.asymmetric([1000, 50999], [1, 1])
    assert not p.asymmetric([1, 60000], [1, 10002])


def record(name, service, before, after, n=30):
    return {
        "service": service,
        "operation": name,
        "before": {"p50_ms": before, "requests": n},
        "after": {"p50_ms": after, "requests": n},
    }


def test_identical_service_and_sparse_or_ambiguous_records_cannot_confirm():
    x = record("store.A/Get", "s", 1, 51)
    y = record("/store.A/Get", "t", 2, 2)
    assert p.screen([x, y])["slow"] == [["s", "t", "store.A/Get"]]
    assert p.screen([x, y], True)["slow"] == []
    assert p.screen([x, y, {**y, "operation": "store.A/Get"}])["ambiguous"] == 1
    assert p.screen([x, y, {**y, "operation": "store.A/Get"}])["slow"] == []
    assert p.screen([x, {**y, "service": "s"}])["slow"] == []
    assert p.screen([x, {**y, "before": None}])["slow"] == []
    assert p.screen([x, record("store.A/Get", "t", 1, 1, 29)])["slow"] == []
    assert p.screen([x, {**y, "operation": "else.A/Get"}])["slow"] == []
