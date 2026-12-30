"""R328. Standalone entry point for the isolated recommendation service."""

from __future__ import annotations

import json
import runpy
import sys
import threading
import time
from pathlib import Path
from random import Random

STATE = Path("/var/run/timing")
METHODS = {
    "/hipstershop.RecommendationService/ListRecommendations": "business",
    "/grpc.health.v1.Health/Check": "health",
}


class Measurement:
    """Per-handler state. Keep only timings and success flags."""

    def __init__(self, clock, case, ms):
        self.clock = clock
        self.case = case
        self.ms = ms
        self.waited = 0
        self.spans = []
        self.wall = clock.time_ns()
        self.start = clock.monotonic_ns()

    def pause(self):
        if self.ms and not self.waited:
            start = self.clock.monotonic_ns()
            self.clock.sleep(self.ms / 1000)
            self.waited = self.clock.monotonic_ns() - start

    def call(self, rpc, *args, **kwargs):
        success = False
        begin = self.clock.monotonic_ns() - self.start
        try:
            response = rpc(*args, **kwargs)
            success = True
        finally:
            stop = self.clock.monotonic_ns() - self.start
            self.spans.append([begin, stop, success])
        # Only a successful synchronous return can trigger the post-catalog wait.
        if self.case == 3:
            self.pause()
        return response


class Fixture:
    def __init__(self, path, delays=None, *, clock=time):
        self.path = path
        self.clock = clock
        if delays is None:
            delays = json.loads(
                Path(__file__).with_name("delays.json").read_text("ascii")
            )
        self.delays = tuple(delays)
        self.lock = threading.Lock()
        self.local = threading.local()
        self.case = None
        self.seen = dict.fromkeys(METHODS.values(), 0)
        self.streams = {}

    def schedule(self, method, now):
        try:
            control = json.loads((self.path / "until").read_text("ascii"))
        except (FileNotFoundError, ValueError):
            return 0, 0
        if not isinstance(control, list) or len(control) != 2:
            return 0, 0
        end, case = control
        if (
            type(end) not in (int, float)
            or not now < end <= now + 2700
            or type(case) is not int
            or case not in (2, 3, 4)
            or (case != 4 and method == "health")
        ):
            return 0, 0
        with self.lock:
            if self.case is None:
                self.case = case
                seed = 20261232800 + 2 * case
                self.streams = {"business": Random(seed), "health": Random(seed + 1)}
            if self.case != case:
                return 0, 0
            self.seen[method] += 1
            return self.seen[method], self.streams[method].choice(self.delays)

    def catalog(self, rpc, *args, **kwargs):
        current = getattr(self.local, "business", None)
        if current is None:
            return rpc(*args, **kwargs)
        return current.call(rpc, *args, **kwargs)

    def serve(self, method, handler, request, context):
        n, ms = self.schedule(method, self.clock.monotonic())
        previous = getattr(self.local, "business", None)
        current = Measurement(self.clock, self.case if n else None, ms)
        self.local.business = current if method == "business" else None
        ok = False
        try:
            if current.case in (2, 4):
                current.pause()
            result = handler(request, context)
            ok = True
            return result
        finally:
            full = self.clock.monotonic_ns() - current.start
            end_wall = self.clock.time_ns()
            self.local.business = previous
            line = [
                method,
                n,
                ms,
                current.wall,
                current.waited,
                ok,
                context.is_active(),
                end_wall,
                full,
                current.spans,
            ]
            with (
                self.lock,
                (self.path / "events").open("a", encoding="ascii") as stream,
            ):
                print(json.dumps(line, separators=(",", ":")), file=stream)


def install(grpc, generated, fixture):
    """Wrap the stock blocking stub call. Unrelated RPCs keep their original handlers."""

    class Catalog(generated.ProductCatalogServiceStub):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            original = self.ListProducts

            def measured(*a, **kw):
                return fixture.catalog(original, *a, **kw)

            self.ListProducts = measured

    class Timing(grpc.ServerInterceptor):
        def intercept_service(self, continuation, details):
            rpc = continuation(details)
            method = METHODS.get(details.method)
            if not method or not rpc or not rpc.unary_unary:
                return rpc

            def measured(request, context):
                return fixture.serve(method, rpc.unary_unary, request, context)

            return grpc.unary_unary_rpc_method_handler(
                measured,
                request_deserializer=rpc.request_deserializer,
                response_serializer=rpc.response_serializer,
            )

    factory = grpc.server

    def instrumented(*args, **kwargs):
        kwargs["interceptors"] = (*(kwargs.get("interceptors") or ()), Timing())
        return factory(*args, **kwargs)

    generated.ProductCatalogServiceStub = Catalog
    grpc.server = instrumented


def main():
    import grpc

    sys.path.insert(0, str(Path.cwd()))
    import demo_pb2_grpc

    install(grpc, demo_pb2_grpc, Fixture(STATE))
    runpy.run_path("recommendation_server.py", run_name="__main__")


if __name__ == "__main__":
    main()
