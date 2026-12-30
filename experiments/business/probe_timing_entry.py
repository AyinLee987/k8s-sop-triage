"""Test-only server entry point for a disposable copy with a shared, bounded RPC delay."""

from __future__ import annotations

import json
import runpy
import sys
import threading
import time
from pathlib import Path

STATE = Path("/var/run/timing")
METHODS = {"Check": "health", "ListRecommendations": "business"}


class Fixture:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.seen = dict.fromkeys(METHODS.values(), 0)

    def schedule(self, method, now):
        """The two RPC families never advance each other's counters."""
        flag = self.path / "until"
        if not flag.is_file():
            return 0, 0
        end = float(flag.read_text(encoding="ascii"))
        if not now < end <= now + 2700:
            return 0, 0
        with self.lock:
            self.seen[method] += 1
            n = self.seen[method]
        return n, 1100 if n % 17 == 0 else 590

    def serve(self, method, handler, request, context):
        n, ms = self.schedule(method, time.monotonic())
        stamp = time.time_ns()
        start = time.monotonic_ns()
        if ms:
            time.sleep(ms / 1000)
        waited = time.monotonic_ns() - start
        ok = False
        try:
            result = handler(request, context)
            ok = True
            return result
        finally:
            # A returned handler need not have reached the client before its deadline.
            line = [method, n, ms, stamp, waited, ok, context.is_active()]
            with (
                self.lock,
                (self.path / "events").open("a", encoding="ascii") as stream,
            ):
                print(json.dumps(line, separators=(",", ":")), file=stream)


def main():
    import grpc

    fixture = Fixture(STATE)

    class Timing(grpc.ServerInterceptor):
        def intercept_service(self, continuation, details):
            rpc = continuation(details)
            method = METHODS.get(details.method.rsplit("/", 1)[-1])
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

    grpc.server = instrumented
    sys.path.insert(0, str(Path.cwd()))
    runpy.run_path("recommendation_server.py", run_name="__main__")


if __name__ == "__main__":
    main()
