"""Run stock PlaceOrder against local, card-free test doubles, including a failed Charge."""

from __future__ import annotations

import json
import secrets
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

SINK = "opentelemetry.proto.collector.trace.v1.TraceService"
SEQUENCE = ("GetCart", "GetProduct", "Convert", "GetQuote", "Convert", "Charge")
DELAYS = {
    "quick": {},
    "catalog": {1: 240},
    "freight": {4: 240},
    "payment": {5: 240},
    "split": {1: 120, 5: 120},
    "both": {1: 240, 5: 240},
}


def check(ok):
    if not ok:
        raise ValueError("unexpected rejected order fixture")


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
    check(server.add_insecure_port(f"127.0.0.1:{port}") == port)
    server.start()
    return server


class Trial:
    def __init__(self, pb, grpc, otlp):
        self.pb, self.grpc, self.otlp = pb, grpc, otlp
        self.lock = threading.Lock()
        self.rows = {}
        self.registered = set()
        self.spans = []
        self.foreign = 0
        self.batch = 0
        self.active = None

    def rpc(self, method, q, context):
        start = time.perf_counter_ns()
        pb = self.pb
        headers = [v for k, v in context.invocation_metadata() if k == "traceparent"]
        check(len(headers) == 1)
        with self.lock:
            current = self.active
            i = len(current["steps"])
            check(method == SEQUENCE[i])
            if i != 5 and method == "Convert":
                check(headers[0].split("-")[1] != current["tid"])
            else:
                check(headers[0].split("-")[1] == current["tid"])
            wait = DELAYS[current["case"]].get(i, 0)
        if method == "GetCart":
            check(q.user_id == "fixture")
            answer = pb.Cart(
                user_id=q.user_id, items=[pb.CartItem(product_id="test", quantity=1)]
            )
        elif method == "GetProduct":
            check(q.id == "test")
            answer = pb.Product(
                id=q.id, price_usd=pb.Money(currency_code="USD", units=5)
            )
        elif method == "GetQuote":
            check(len(q.items) == 1 and q.items[0].product_id == "test")
            answer = pb.GetQuoteResponse(
                cost_usd=pb.Money(currency_code="USD", units=2)
            )
        elif method == "Convert":
            answer = getattr(q, "from")
            check(
                answer.units == (5 if i == 2 else 2)
                and answer.currency_code == "USD"
                and q.to_code == "USD"
            )
        else:
            check(
                method == "Charge"
                and not q.HasField("credit_card")
                and q.amount.units == 7
                and q.amount.currency_code == "USD"
                and q.amount.nanos == 0
            )
            answer = None
        if wait:
            time.sleep(wait / 1000)
        with self.lock:
            check(
                self.active is current
                and len(current["steps"]) == i
                and context.is_active()
            )
            current["steps"].append((start, time.perf_counter_ns(), headers[0]))
        if method == "Charge":
            context.abort(self.grpc.StatusCode.FAILED_PRECONDITION, "fixture-declined")
        return answer

    def receive(self, q, context):
        with self.lock:
            self.batch += 1
            check(self.batch <= 48)
            for rs in q.resource_spans:
                names = [
                    item.value.string_value
                    for item in rs.resource.attributes
                    if item.key == "service.name"
                ]
                for scope in rs.scope_spans:
                    for s in scope.spans:
                        if s.trace_id.hex() not in self.registered:
                            self.foreign += 1
                            continue
                        check(len(self.spans) < 200 and names == ["checkoutservice"])
                        self.spans.append(s)
        return self.otlp.ExportTraceServiceResponse()

    def visit(self, call, case):
        tid = secrets.token_hex(16)
        parent = secrets.token_hex(8)
        with self.lock:
            check(self.active is None and tid not in self.registered)
            self.registered.add(tid)
            self.active = {"tid": tid, "parent": parent, "case": case, "steps": []}
        pb = self.pb
        q = pb.PlaceOrderRequest(
            user_id="fixture", user_currency="USD", address=pb.Address()
        )
        meta = (("traceparent", f"00-{tid}-{parent}-01"),)
        begin = time.perf_counter_ns()
        try:
            call(q, metadata=meta, timeout=5)
        except self.grpc.RpcError as e:
            end = time.perf_counter_ns()
            check(
                e.code() == self.grpc.StatusCode.INTERNAL
                and "fixture-declined" in e.details()
                and "failed to charge card" in e.details()
            )
        else:
            raise ValueError("unexpected acceptance")
        with self.lock:
            ev = self.active
            stamps = [n for start, stop, _ in ev["steps"] for n in (start, stop)]
            check(
                len(stamps) == 12
                and [begin, *stamps, end] == sorted([begin, *stamps, end])
            )
            self.rows[tid] = {**ev, "begin": begin, "end": end}
            self.active = None

    def result(self):
        for tid, r in self.rows.items():
            a = r["begin"]
            points = [(start - a, stop - a) for start, stop, _ in r["steps"]]
            selected = [s for s in self.spans if s.trace_id.hex() == tid]
            yield {
                "case": r["case"],
                "upper": r["end"] - a,
                "points": points,
                **timing(r, selected),
            }


def timing(row, spans):
    roots = [
        s
        for s in spans
        if s.kind == 2
        and s.name.lstrip("/") == "hipstershop.CheckoutService/PlaceOrder"
    ]
    charges = [
        s
        for s in spans
        if s.kind == 3 and s.name.lstrip("/") == "hipstershop.PaymentService/Charge"
    ]
    if len(roots) != 1 or len(charges) != 1:
        return {"invalid": "missing_or_duplicate"}
    root, charge = roots[0], charges[0]
    if (
        not any(root.span_id)
        or not any(charge.span_id)
        or root.span_id == charge.span_id
        or root.parent_span_id.hex() != row["parent"]
        or charge.parent_span_id != root.span_id
        or row["steps"][5][2] != f"00-{row['tid']}-{charge.span_id.hex()}-01"
    ):
        return {"invalid": "link"}
    if not (root.status.code == charge.status.code == 2):
        return {"invalid": "status"}
    begin = root.start_time_unix_nano
    if not (
        0
        < begin
        <= charge.start_time_unix_nano
        <= charge.end_time_unix_nano
        <= root.end_time_unix_nano
    ):
        return {"invalid": "clock"}
    return {
        "total": root.end_time_unix_nano - begin,
        "start": charge.start_time_unix_nano - begin,
        "duration": charge.end_time_unix_nano - charge.start_time_unix_nano,
    }


def main(schedule):
    import demo_pb2 as pb
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as otlp

    check(
        len(schedule) == 18
        and all(sorted(schedule[i : i + 6]) == sorted(DELAYS) for i in (0, 6, 12))
    )
    b = Trial(pb, grpc, otlp)
    sink = serve(
        grpc, 14317, [(SINK, "Export", otlp.ExportTraceServiceRequest, b.receive)]
    )
    services = [
        ("Cart", "GetCart", pb.GetCartRequest),
        ("ProductCatalog", "GetProduct", pb.GetProductRequest),
        ("Shipping", "GetQuote", pb.GetQuoteRequest),
        ("Currency", "Convert", pb.CurrencyConversionRequest),
        ("Payment", "Charge", pb.ChargeRequest),
    ]
    server = serve(
        grpc,
        13550,
        [
            ("hipstershop." + svc + "Service", method, cls, partial(b.rpc, method))
            for svc, method, cls in services
        ],
    )
    try:
        with grpc.insecure_channel("127.0.0.1:5050") as channel:
            grpc.channel_ready_future(channel).result(timeout=22)
            call = channel.unary_unary(
                "/hipstershop.CheckoutService/PlaceOrder",
                request_serializer=lambda q: q.SerializeToString(),
            )
            time.sleep(2)
            for case in ["quick", *schedule]:
                b.visit(call, case)
        time.sleep(11)
        with b.lock:
            for row in b.result():
                print(json.dumps(row, separators=(",", ":")), flush=True)
            print(
                json.dumps(
                    {
                        "finished": len(b.rows),
                        "grpc": grpc.__version__,
                        "batches": b.batch,
                        "other": b.foreign,
                    }
                )
            )
    finally:
        server.stop(0).wait(2)
        sink.stop(0).wait(2)


if __name__ == "__main__":
    main(json.loads(sys.argv[1]))
