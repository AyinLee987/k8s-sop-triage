"""R328. Synthetic unary calls with deterministic handler and child timings."""

import json
from concurrent.futures import ThreadPoolExecutor
from random import Random
from threading import Barrier
from types import SimpleNamespace

import pytest

from experiments.business import rpc_split_entry as entry

MS = 10**6
WALL = 10**18
LIVE = SimpleNamespace(is_active=lambda: True)


class Clock:
    tick = 0

    def time_ns(self):
        return WALL + self.tick

    def monotonic(self):
        return self.tick / 1e9

    def monotonic_ns(self):
        return self.tick

    def sleep(self, seconds):
        self.tick += round(seconds * 1e9)


def fixture(path, case):
    (path / "until").write_text(json.dumps([90.0, case]))
    return entry.Fixture(path, [500], clock=Clock())


def rows(path):
    return [json.loads(line) for line in (path / "events").read_text().splitlines()]


@pytest.mark.parametrize("case", [1, 2, 3, 4])
def test_blocking_stub_and_server_interceptor_measure_the_same_handler(tmp_path, case):
    fx = fixture(tmp_path, case)
    result = object()

    class Stub:
        def __init__(self, channel):
            self.ListProducts = channel

    def catalog(payload, *, timeout):
        assert payload == "private" and timeout == 2
        fx.clock.sleep(0.013)
        return result

    def unary(callback, **kwargs):
        return SimpleNamespace(unary_unary=callback, **kwargs)

    grpc = SimpleNamespace(
        ServerInterceptor=object,
        server=lambda *args, **kwargs: kwargs["interceptors"],
        unary_unary_rpc_method_handler=unary,
    )
    generated = SimpleNamespace(ProductCatalogServiceStub=Stub)
    entry.install(grpc, generated, fx)
    stub = generated.ProductCatalogServiceStub(catalog)
    previous, timing = grpc.server(object(), interceptors=["existing"])
    assert previous == "existing"

    def handler(request, context):
        fx.clock.sleep(0.002)
        value = stub.ListProducts(request, timeout=2)
        fx.clock.sleep(0.003)
        return value

    rpc = unary(handler, request_deserializer=bytes, response_serializer=str)

    def wrap(method):
        return timing.intercept_service(lambda _: rpc, SimpleNamespace(method=method))

    assert wrap("/unrelated/Check") is rpc
    assert wrap("/unrelated/ListRecommendations") is rpc
    service = wrap("/hipstershop.RecommendationService/ListRecommendations")
    assert service.request_deserializer is bytes and service.response_serializer is str
    assert service.unary_unary("private", LIVE) is result
    ms = 0 if case == 1 else 500
    start = (2 + (500 if case in (2, 4) else 0)) * MS
    full = (ms + 18) * MS
    assert rows(tmp_path) == [
        [
            "business",
            int(bool(ms)),
            ms,
            WALL,
            ms * MS,
            True,
            True,
            WALL + full,
            full,
            [[start, start + 13 * MS, True]],
        ]
    ]
    assert "private" not in (tmp_path / "events").read_text()
    health = wrap("/grpc.health.v1.Health/Check")
    # Simulate an unexpected downstream call in a health check. It must not bind.
    assert health.unary_unary("private", LIVE) is result
    last = rows(tmp_path)[-1]
    assert last[:3] == ["health", 1 if case == 4 else 0, 500 if case == 4 else 0]
    assert last[9] == [] and last[8] == (518 if case == 4 else 18) * MS


def test_post_wait_requires_success_and_never_changes_the_error(tmp_path):
    fx = fixture(tmp_path, 3)

    def problem():
        fx.clock.sleep(0.022)
        raise LookupError("private")

    with pytest.raises(LookupError, match="private"):
        fx.serve("business", lambda *_: fx.catalog(problem), None, LIVE)
    assert fx.catalog(lambda: "outside") == "outside"
    assert fx.local.business is None
    event = rows(tmp_path)[0]
    assert event[:7] == ["business", 1, 500, WALL, 0, False, True]
    assert event[8:] == [22 * MS, [[0, 22 * MS, False]]]
    assert "private" not in (tmp_path / "events").read_text()


def test_no_fabricated_matching_and_no_post_wait_on_another_thread(tmp_path):
    fx = fixture(tmp_path, 3)
    with ThreadPoolExecutor(max_workers=1) as other:
        handler = lambda *_: other.submit(fx.catalog, lambda: 7).result(timeout=5)
        assert fx.serve("business", handler, None, LIVE) == 7
    event = rows(tmp_path)[0]
    assert event[4] == 0 and event[9] == []


def test_multiple_children_remain_visible_with_exactly_one_wait(tmp_path):
    fx = fixture(tmp_path, 3)

    def handler(*_):
        for _ in range(2):
            fx.catalog(fx.clock.sleep, 0.001)

    ended = SimpleNamespace(is_active=lambda: False)
    fx.serve("business", handler, None, ended)
    event = rows(tmp_path)[0]
    assert event[4:7] == [500 * MS, True, False]
    assert event[8:] == [502 * MS, [[0, MS, True], [501 * MS, 502 * MS, True]]]


def test_concurrent_interleaving_has_independent_spans(tmp_path):
    fx = entry.Fixture(tmp_path, [1])
    barrier = Barrier(2, timeout=5)

    def handler(n, context):
        barrier.wait()
        for _ in range(n):
            fx.catalog(lambda: None)
        barrier.wait()
        return n

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda n: fx.serve("business", handler, n, LIVE), (1, 2))
        )
    assert results == [1, 2]
    events = rows(tmp_path)
    assert sorted(len(e[9]) for e in events) == [1, 2]
    for event in events:
        assert all(0 <= start <= end <= event[8] and ok for start, end, ok in event[9])


@pytest.mark.parametrize("case", [2, 3, 4])
def test_independent_draws_and_bounded_activation(tmp_path, case):
    population = list(range(1, 488))
    fx = entry.Fixture(tmp_path, population)
    path = tmp_path / "until"
    assert fx.schedule("business", 0) == (0, 0)
    for control in ("[", "200", "[30,true]", "[20,2.0]", "[30,5]", "[3000,2]"):
        path.write_text(control)
        assert fx.schedule("business", 0) == (0, 0)
    path.write_text(json.dumps([90, case]))
    assert fx.schedule("business", 90) == (0, 0)
    first = 20261232800 + 2 * case
    business, health = Random(first), Random(first + 1)
    for i in range(1, 18):
        assert fx.schedule("business", 5) == (i, business.choice(population))
        expected = (i, health.choice(population)) if case == 4 else (0, 0)
        assert fx.schedule("health", 5) == expected
    path.write_text(json.dumps([90, 4 if case != 4 else 2]))
    assert fx.schedule("business", 5) == (0, 0)
