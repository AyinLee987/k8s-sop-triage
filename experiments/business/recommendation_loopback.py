"""Exercise two concurrent recommendations over real, local-only unary gRPC.

Optional dependencies are loaded only by run(). No cluster access, external
addresses, generated code imports, credentials or changes to upstream files.
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from secrets import SystemRandom, token_hex
from threading import Barrier, Lock
from time import get_clock_info, perf_counter_ns, sleep
from types import SimpleNamespace

from . import recommendation_log, upstream
from .recommendation_intervals import CHILD, PARENT, Span
from .recommendation_pairs import Capture, Receipt, summarize

_PROTO = "src/frontend/genproto/demo.pb.go"
_PRODUCTS = [f"DEMO{i:06d}" for i in range(9)]
_WAITS_MS = ((0, 0), (240, 0), (0, 240), (120, 120))
_OPTIONS = (("grpc.enable_http_proxy", 0), ("grpc.enable_retries", 0))
_TIMEOUT = 8


def _now():
    return perf_counter_ns() // 1000


def _protocol(source):
    from google.protobuf import descriptor_pool, message_factory

    # Use the exact descriptor in the pinned Go sources without compiling Go
    # or executing any service initialization code.
    path = Path(_PROTO)
    raw = (source / (path.relative_to("src") if source.name == "src" else path)).read_bytes()
    if sha256(raw).hexdigest() != upstream.LOCK[_PROTO]:
        raise ValueError("protobuf source mismatch")
    body = raw.split(b"var file_demo_proto_rawDesc = []byte{\n", 1)[1].split(b"\n}", 1)[0]
    blob = bytes(int(x, 16) for x in re.findall(rb"0x([a-f0-9]{2})", body))
    schema = descriptor_pool.DescriptorPool().AddSerializedFile(blob)

    def message(name):
        return message_factory.GetMessageClass(schema.message_types_by_name[name])

    return SimpleNamespace(
        **{
            n: message(n)
            for n in (
                "Empty",
                "ListProductsResponse",
                "ListRecommendationsRequest",
                "ListRecommendationsResponse",
            )
        }
    )


@contextmanager
def _service(grpc, method, fn, request, response):
    service, rpc = method.split("/")
    with ThreadPoolExecutor(max_workers=3) as pool:
        server = grpc.server(pool, options=(("grpc.so_reuseport", 0),))
        handler = grpc.unary_unary_rpc_method_handler(
            fn, request_deserializer=request.FromString, response_serializer=response.SerializeToString
        )
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(service, {rpc: handler}),))
        port = server.add_insecure_port("127.0.0.1:0")
        if not port:
            raise RuntimeError("loopback port unavailable")
        server.start()
        try:
            with grpc.insecure_channel(f"127.0.0.1:{port}", options=_OPTIONS) as channel:
                yield channel.unary_unary(
                    "/" + method,
                    request_serializer=request.SerializeToString,
                    response_deserializer=response.FromString,
                )
        finally:
            server.stop(0).wait(timeout=_TIMEOUT)


def _meta(context, name):
    (key,) = [m.value for m in context.invocation_metadata() if m.key == name]
    return key


def _wait(ms):
    if ms:
        sleep(ms / 1000)


class _Pair:
    """Separate collector streams from the independent trial tickets at both servers."""

    def __init__(self, plan):
        self.tickets = {token_hex(12): delays for delays in plan}
        self.trace = token_hex(16)
        self.ready = Barrier(2, timeout=_TIMEOUT / 2)
        self.lock = Lock()
        self.handlers = []
        self.clients = []
        self.received = []
        self.entered = []

    def catalog(self, proto, context):
        ticket = _meta(context, "trial")
        child = _meta(context, "client")
        left = _now()
        _wait(self.tickets[ticket][0])
        result = proto.ListProductsResponse()
        for key in _PRODUCTS:
            result.products.add(id=key)
        right = _now()
        with self.lock:
            self.received.append((ticket, child, left, right))
        return result

    def recommend(self, code, proto, lookup, request, context):
        ticket = _meta(context, "trial")
        span = token_hex(8)
        with self.lock:
            self.entered.append((ticket, span))
        _, selection = self.tickets[ticket]
        lines = []
        options = list(set(_PRODUCTS) - set(request.product_ids))

        def catalog(request):
            child = token_hex(8)
            left = _now()
            value = lookup(request, timeout=_TIMEOUT / 2, metadata=(("trial", ticket), ("client", child)))
            right = _now()
            with self.lock:
                self.clients.append(Span("recommendation", self.trace, child, span, CHILD, left, right))
            return value

        def choose(population, n):
            if list(population) != list(range(8)) or n != 5:
                raise ValueError("unexpected product count")
            _wait(selection)
            return sorted(population, key=options.__getitem__)[:n]

        def log(text):
            lines.append((_now(), text))

        ns = {
            "demo_pb2": proto,
            "random": SimpleNamespace(sample=choose),
            "logger": SimpleNamespace(info=log),
            "product_catalog_stub": SimpleNamespace(ListProducts=catalog),
        }
        exec(code, ns)  # noqa: S102 - the original hash-pinned method only
        self.ready.wait()
        start = _now()
        result = ns["ListRecommendations"](None, request, context)
        end = _now()
        ((marker, line),) = lines
        if line != recommendation_log.PREFIX + repr(_PRODUCTS[1:6]):
            raise ValueError("unexpected list marker")
        with self.lock:
            self.handlers.append(Span("recommendation", self.trace, span, None, PARENT, start, end, marker))
        return result

    def capture(self):
        if (
            len(self.entered) != 2
            or len(self.received) != 2
            or len(self.handlers) != 2
            or len(self.clients) != 2
        ):
            raise ValueError("missing or retried invocation")
        handlers = dict(self.entered)
        received = {ticket: (child, left, right) for ticket, child, left, right in self.received}
        if handlers.keys() != self.tickets.keys() or received.keys() != self.tickets.keys():
            raise ValueError("server tickets disagree")
        receipts = []
        for ticket, (inside, outside) in self.tickets.items():
            child, left, right = received[ticket]
            receipts.append(Receipt(handlers[ticket], child, (inside > 0, outside > 0), left, right))
        random = SystemRandom()
        random.shuffle(self.handlers)
        random.shuffle(self.clients)
        return Capture(tuple(self.handlers), tuple(self.clients), tuple(receipts))


def _schedule():
    pairs = list(combinations(_WAITS_MS, 2))
    return pairs + [pair[::-1] for pair in reversed(pairs)]


def run(source: Path, *, precision=False):
    import google.protobuf
    import grpc

    if (grpc.__version__, google.protobuf.__version__) != ("1.59.2", "4.25.0"):
        raise RuntimeError("use the experiment's pinned grpcio and protobuf versions")
    clock = get_clock_info("perf_counter")
    if not clock.monotonic or clock.adjustable or not 0 < clock.resolution <= 1e-6:
        raise RuntimeError("a monotonic performance counter with microsecond resolution is required")
    code = recommendation_log._load(source.resolve())
    proto = _protocol(source.resolve())
    # The routing table is immutable once the servers start. Late or duplicate
    # calls can never be accidentally charged to the following pair.
    warmup = _Pair((_WAITS_MS[0], _WAITS_MS[0]))
    pairs = [_Pair(plan) for plan in _schedule()]
    router = {ticket: pair for pair in (warmup, *pairs) for ticket in pair.tickets}

    def serve_catalog(_, context):
        return router[_meta(context, "trial")].catalog(proto, context)

    def serve_recommendation(request, context):
        return router[_meta(context, "trial")].recommend(code, proto, lookup, request, context)

    def invoke(ticket):
        req = proto.ListRecommendationsRequest(product_ids=_PRODUCTS[:1])
        result = recommend(req, timeout=_TIMEOUT, metadata=(("trial", ticket),))
        if list(result.product_ids) != _PRODUCTS[1:6]:
            raise ValueError("unexpected response payload")

    with (
        _service(grpc, CHILD, serve_catalog, proto.Empty, proto.ListProductsResponse) as lookup,
        _service(
            grpc,
            PARENT,
            serve_recommendation,
            proto.ListRecommendationsRequest,
            proto.ListRecommendationsResponse,
        ) as recommend,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        for pair in (warmup, *pairs):
            jobs = [pool.submit(invoke, ticket) for ticket in pair.tickets]
            for job in jobs:
                job.result(timeout=_TIMEOUT + 1)
    # An incomplete run has no score. No skipping timeouts, retries or timing noise.
    warmup.capture()
    captures = [p.capture() for p in pairs]
    result = summarize(captures)
    if result != summarize([Capture(c.handlers[::-1], c.clients[::-1], c.truth) for c in reversed(captures)]):
        raise ValueError("order-sensitive assignment")
    if precision:
        from .recommendation_precision import compare

        result["precision"] = compare(captures)
    return {
        "revision": upstream.REVISION,
        "grpcio": grpc.__version__,
        "protobuf": google.protobuf.__version__,
        "clock_resolution_s": clock.resolution,
        "warmup": 2,
        "injected_ms": _WAITS_MS,
        **result,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument(
        "--precision", action="store_true", help="replay the same observations on coarser clocks"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.source, precision=args.precision), separators=(",", ":")))


if __name__ == "__main__":
    main()
