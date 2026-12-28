"""Bounded local HTTP requests, two unary services, and a private OTLP sink."""

import http.client
import json
import secrets
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import partial

ITEM = "OLJCESPC7Z"
TRACE = "opentelemetry.proto.collector.trace.v1.TraceService"
KEYS = (
    "rpc.method",
    "rpc.service",
    "rpc.system",
    "rpc.grpc.status_code",
    "http.method",
    "http.target",
    "http.status_code",
    "http.request.method",
    "url.path",
    "http.response.status_code",
)


def require(ok):
    if not ok:
        raise ValueError("unexpected trace fixture")


def attributes(attrs, keys):
    seen = {}
    for item in attrs:
        if item.key not in keys:
            continue
        field = item.value.WhichOneof("value")
        if item.key in seen or field not in ("string_value", "int_value"):
            return {"malformed": True}
        seen[item.key] = getattr(item.value, field)
    return seen


def emit(**values):
    print(json.dumps(values, separators=(",", ":")), flush=True)


class Batch:
    def __init__(self, pb, otlp):
        self.pb = pb
        self.otlp = otlp
        self.current = None
        self.lock = threading.Lock()
        self.spans = []
        self.batches = 0
        self.foreign = 0
        self.exports = 0
        self.registered = set()
        self.observed = []

    def receive(self, request, context):
        with self.lock:
            self.batches += 1
            require(self.batches <= 32)
            for rs in request.resource_spans:
                name = attributes(rs.resource.attributes, ["service.name"]).get(
                    "service.name"
                )
                for scope in rs.scope_spans:
                    for s in scope.spans:
                        tid = s.trace_id.hex()
                        if tid not in self.registered:
                            if s.name.lstrip("/") == TRACE + "/Export" and s.kind == 3:
                                self.exports += 1
                            else:
                                self.foreign += 1
                            continue
                        require(len(self.spans) < 180)
                        self.spans.append(
                            {
                                "batch": self.batches,
                                "trace": tid,
                                "id": s.span_id.hex(),
                                "parent": s.parent_span_id.hex(),
                                "service": name,
                                "kind": s.kind,
                                "name": s.name,
                                "status": s.status.code,
                                "start": s.start_time_unix_nano,
                                "end": s.end_time_unix_nano,
                                "attrs": attributes(s.attributes, KEYS),
                                "lost": s.dropped_attributes_count,
                            }
                        )
        return self.otlp.ExportTraceServiceResponse()

    def rpc(self, method, q, context):
        started = time.perf_counter_ns()
        parent = [v for k, v in context.invocation_metadata() if k == "traceparent"]
        visitor, condition = self.current
        if method == "GetProduct":
            require(q.id == ITEM)
            answer = self.pb.Product(
                id=ITEM,
                name="Test item",
                price_usd=self.pb.Money(currency_code="USD", units=10),
            )
        else:
            require(
                method == "AddItem"
                and q.user_id == visitor
                and q.item.product_id == ITEM
                and q.item.quantity == 1
            )
            answer = self.pb.Empty()
        if condition == "B":
            time.sleep(0.2)
        elif (condition, method) in (("A", "AddItem"), ("G", "GetProduct")):
            time.sleep(0.4)
        require(context.is_active())
        self.observed.append([method, parent, time.perf_counter_ns() - started])
        return answer

    def visit(self, condition, index):
        visitor = str(uuid.uuid4())
        self.current = (visitor, condition)
        self.observed = []
        tid = secrets.token_hex(16)
        parent = secrets.token_hex(8)
        with self.lock:
            require(tid not in self.registered)
            self.registered.add(tid)
        data = f"product_id={ITEM}&quantity=1".encode()
        h = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5)
        paused = 0
        try:
            h.putrequest("POST", "/cart")
            h.putheader("Cookie", "shop_session-id=" + visitor)
            h.putheader("Content-Type", "application/x-www-form-urlencoded")
            h.putheader("Content-Length", str(len(data)))
            h.putheader("traceparent", "00-" + tid + "-" + parent + "-01")
            h.endheaders()
            if condition == "T":
                h.send(data[:-1])
                start = time.perf_counter_ns()
                time.sleep(0.4)
                paused = time.perf_counter_ns() - start
                h.send(data[-1:])
            else:
                h.send(data)
            response = h.getresponse()
            response.read()
            emit(
                visit=visitor,
                trace=tid,
                parent=parent,
                code=response.status,
                redirect=response.getheader("Location") == "/cart",
                condition=condition,
                index=index,
                observed=self.observed,
                paused=paused,
            )
        finally:
            h.close()


def serve(grpc, port, services):
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    for service, method, cls, fn in services:
        handler = grpc.unary_unary_rpc_method_handler(
            fn,
            request_deserializer=cls.FromString,
            response_serializer=lambda obj: obj.SerializeToString(),
        )
        server.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler(service, {method: handler}),)
        )
    require(server.add_insecure_port(f"127.0.0.1:{port}") == port)
    server.start()
    return server


def ready():
    for _ in range(60):
        conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=2)
        try:
            conn.request(
                "GET",
                "/_healthz",
                headers={"Cookie": "shop_session-id=x-readiness-probe"},
            )
            res = conn.getresponse()
            res.read()
            if res.status == 200:
                return
        except OSError:
            pass
        finally:
            conn.close()
        time.sleep(0.25)
    raise RuntimeError("startup")


def main(order):
    import demo_pb2 as pb
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as otlp

    require(order in ("forward", "reverse"))
    b = Batch(pb, otlp)
    collector = serve(
        grpc, 14317, [(TRACE, "Export", otlp.ExportTraceServiceRequest, b.receive)]
    )
    server = serve(
        grpc,
        13550,
        [
            (
                "hipstershop.ProductCatalogService",
                "GetProduct",
                pb.GetProductRequest,
                partial(b.rpc, "GetProduct"),
            ),
            (
                "hipstershop.CartService",
                "AddItem",
                pb.AddItemRequest,
                partial(b.rpc, "AddItem"),
            ),
        ],
    )
    try:
        ready()
        time.sleep(2)
        b.visit("H", 0)
        for k in "TGHBA" if order == "forward" else "ABHGT":
            for i in range(1, 4):
                b.visit(k, i)
        time.sleep(11)
        with b.lock:
            for x in b.spans:
                emit(span=x)
            emit(
                completed=order,
                grpc=grpc.__version__,
                exports=b.exports,
                batches=b.batches,
                foreign=b.foreign,
            )
    finally:
        server.stop(0).wait(2)
        collector.stop(0).wait(2)


if __name__ == "__main__":
    main(sys.argv[1])
