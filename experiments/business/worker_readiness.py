"""Controllable list dependency. Never issue a health call or access the Kubernetes API."""

from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

PRODUCTS = tuple(f"item-{i}" for i in range(9))
NOW = time.perf_counter_ns
T0 = NOW()


def require(ok):
    if not ok:
        raise ValueError("unverified request")


def emit(**values):
    print(json.dumps(values, separators=(",", ":")), flush=True)


def interval(stage, millis, guard=lambda: True):
    start = NOW()
    while True:
        dt = (NOW() - start) // 1_000_000
        if dt >= millis:
            return
        require(guard())
        emit(stage=stage, ms=dt, at=(NOW() - T0) // 1_000_000)
        time.sleep(0.2)


class Dependency:
    def __init__(self, pb):
        self.pb = pb
        self.condition = threading.Condition()
        self.ready = threading.Event()
        self.ready.set()
        self.active = 0
        self.started = []
        self.released = []

    def list_products(self, request, context):
        with self.condition:
            self.started.append(NOW())
            self.active += 1
            self.condition.notify_all()
        try:
            require(self.ready.wait(18) and context.is_active())
            return self.pb.ListProductsResponse(
                products=[self.pb.Product(id=v) for v in PRODUCTS]
            )
        finally:
            with self.condition:
                self.active -= 1
                self.released.append(NOW())

    def full(self, n):
        return self.active == len(self.started) == n and not self.released

    def exercise(self, number, n, request):
        with self.condition:
            require(not self.active)
            self.started.clear()
            self.released.clear()
            self.ready.clear()
        jobs = []
        try:
            for i in range(n):
                jobs.append(request(i))
            with self.condition:
                require(self.condition.wait_for(lambda: self.full(n), timeout=4))
                begin = NOW()
            interval(
                f"held{number}",
                11000,
                lambda: self.full(n) and all(not call.done() for call in jobs),
            )
            end = NOW()
            require(self.full(n) and all(not call.done() for call in jobs))
        finally:
            self.ready.set()
        for i, job in enumerate(jobs):
            validate(job.result(timeout=5), i)
        with self.condition:
            require(not self.active and len(self.released) == len(self.started) == n)
            emit(
                stage=f"release{number}",
                active=n,
                earliest_release_ns=min(self.released) - begin,
                last_arrival_ns=max(self.started) - begin,
                held_ns=end - begin,
                spread_ns=max(self.started) - min(self.started),
                ok=len(jobs),
                drained=True,
            )


def validate(response, i):
    values = response.product_ids
    require(
        len(values) == len(set(values)) == 5
        and set(values) <= set(PRODUCTS)
        and (i >= len(PRODUCTS) or PRODUCTS[i] not in values)
    )


def main(order):
    import demo_pb2 as pb
    import grpc

    require(order in ("9,10", "10,9"))
    d = Dependency(pb)
    server = grpc.server(ThreadPoolExecutor(max_workers=32))
    method = grpc.unary_unary_rpc_method_handler(
        d.list_products,
        request_deserializer=pb.Empty.FromString,
        response_serializer=pb.ListProductsResponse.SerializeToString,
    )
    server.add_generic_rpc_handlers(
        (
            grpc.method_handlers_generic_handler(
                "hipstershop.ProductCatalogService", {"ListProducts": method}
            ),
        )
    )
    require(server.add_insecure_port("127.0.0.1:13550") == 13550)
    server.start()
    try:
        with grpc.insecure_channel(
            "127.0.0.1:8080", options=(("grpc.enable_retries", 0),)
        ) as channel:
            grpc.channel_ready_future(channel).result(timeout=20)
            rpc = channel.unary_unary(
                "/hipstershop.RecommendationService/ListRecommendations",
                request_serializer=pb.ListRecommendationsRequest.SerializeToString,
                response_deserializer=pb.ListRecommendationsResponse.FromString,
            )

            def request(i):
                ids = PRODUCTS[i : i + 1]
                return rpc.future(
                    pb.ListRecommendationsRequest(user_id=f"user-{i}", product_ids=ids),
                    timeout=26,
                )

            time.sleep(1.5)
            validate(request(0).result(timeout=5), 0)
            interval("pre", 16500)
            for index, n in enumerate(map(int, order.split(",")), 1):
                d.exercise(index, n, request)
                validate(request(0).result(timeout=5), 0)
                interval(f"recovered{index}", 18500)
            emit(stage="done")
            time.sleep(40)
    finally:
        d.ready.set()
        server.stop(1).wait(2)


if __name__ == "__main__":
    main(sys.argv[1])
