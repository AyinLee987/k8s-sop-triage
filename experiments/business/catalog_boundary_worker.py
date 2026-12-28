"""Exercise the stock product catalog and one local relay, entirely over loopback."""

from __future__ import annotations

import itertools
import json
import secrets
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

METHODS = ("Check", "ListProducts", "GetProduct")
HEALTH = "grpc.health.v1.Health"
CAT = "hipstershop.ProductCatalogService"
OTLP = "opentelemetry.proto.collector.trace.v1.TraceService"
PRODUCT = "OLJCESPC7Z"


def service(method):
    return HEALTH if method == "Check" else CAT


def schedule():
    return [METHODS, *itertools.permutations(METHODS)]


def pause_ms(mode, method):
    if method == "Check":
        return 0
    if mode == "relay" or (mode == "detail" and method == "GetProduct"):
        return 205
    return 102 if mode == "split" else 0


def correct(pb, method, raw):
    if method == "Check":
        return raw == b"\x08\x01"
    if method == "GetProduct":
        return pb.Product.FromString(raw).id == PRODUCT
    products = pb.ListProductsResponse.FromString(raw).products
    return (
        len(products) == 9
        and len({x.id for x in products}) == 9
        and PRODUCT in {x.id for x in products}
    )


def server(grpc, port, methods):
    srv = grpc.server(ThreadPoolExecutor(max_workers=3))
    for name, entries in methods.items():
        handlers = {
            key: grpc.unary_unary_rpc_method_handler(fn) for key, fn in entries.items()
        }
        srv.add_generic_rpc_handlers(
            (grpc.method_handlers_generic_handler(name, handlers),)
        )
    if srv.add_insecure_port(f"127.0.0.1:{port}") != port:
        raise RuntimeError("local endpoint unavailable")
    srv.start()
    return srv


def valid_span(span, method):
    # Numeric status and method identity come from the actual exporter.
    attrs = {attr.key: attr.value for attr in span.attributes}
    rpc = service(method)
    fields = {"rpc.system": "grpc", "rpc.method": method, "rpc.service": rpc}
    return (
        span.kind == 2
        and span.name.lstrip("/") == rpc + "/" + method
        and span.status.code in (0, 1)
        and all(k in attrs and attrs[k].string_value == v for k, v in fields.items())
        and "rpc.grpc.status_code" in attrs
        and attrs["rpc.grpc.status_code"].WhichOneof("value") == "int_value"
        and attrs["rpc.grpc.status_code"].int_value == 0
        and span.end_time_unix_nano > span.start_time_unix_nano > 0
    )


def stubs(channel):
    return {k: channel.unary_unary("/" + service(k) + "/" + k) for k in METHODS}


class Trial:
    def __init__(self, mode, otlp, upstream):
        self.mode = mode
        self.otlp = otlp
        self.up = stubs(upstream)
        self.lock = threading.Lock()
        self.receipts = {}
        self.parents = {}
        self.ids = {}
        self.foreign = 0
        self.tcp = []
        self.exports = 0

    def collect(self, raw, context):
        req = self.otlp.ExportTraceServiceRequest.FromString(raw)
        with self.lock:
            self.exports += 1
            for res in req.resource_spans:
                for scope in res.scope_spans:
                    for span in scope.spans:
                        tid = span.trace_id.hex()
                        row = self.receipts.get(tid)
                        if row is None:
                            self.foreign += 1
                            continue
                        sid = span.span_id.hex()
                        label = self.ids.setdefault(sid, len(self.ids) + 1)
                        row["spans"].append(
                            {
                                "id": label,
                                "parent": self.parents.get(
                                    span.parent_span_id.hex(), -1
                                ),
                                "valid": len(sid) == 16
                                and int(sid, 16) > 0
                                and sid not in self.parents
                                and valid_span(span, row["method"]),
                                "duration": span.end_time_unix_nano
                                - span.start_time_unix_nano,
                            }
                        )
        return self.otlp.ExportTraceServiceResponse().SerializeToString()

    def relay(self, method, raw, context):
        (tag,) = [v for k, v in context.invocation_metadata() if k == "traceparent"]
        version, tid, parent, sampled = tag.split("-")
        with self.lock:
            row = self.receipts[tid]
            if (
                (version, sampled) != ("00", "01")
                or self.parents[parent] != row["i"]
                or row["method"] != method
                or "upstream" in row
            ):
                raise ValueError("inconsistent relay identity")
            row["upstream"] = None
        t = time.perf_counter_ns()
        reply = self.up[method](raw, timeout=4, metadata=(("traceparent", tag),))
        received = time.perf_counter_ns()
        wait = pause_ms(self.mode, method)
        if wait:
            time.sleep(wait / 1000)
        end = time.perf_counter_ns()
        row.update(upstream=received - t, post=end - received)
        return reply

    def call(self, client, pb, method, group):
        tid = secrets.token_hex(16)
        parent = secrets.token_hex(8)
        with self.lock:
            if tid in self.receipts or parent in self.parents or parent in self.ids:
                raise ValueError("duplicate trace identity")
            i = len(self.receipts)
            row = {"i": i, "group": group, "method": method, "spans": []}
            self.receipts[tid] = row
            self.parents[parent] = i
        tag = f"00-{tid}-{parent}-01"
        request = (
            pb.GetProductRequest(id=PRODUCT).SerializeToString()
            if method == "GetProduct"
            else b""
        )
        t = time.perf_counter_ns()
        value = client[method](request, timeout=6, metadata=(("traceparent", tag),))
        row["elapsed"] = time.perf_counter_ns() - t
        row["ok"] = correct(pb, method, value)
        if not row["ok"]:
            raise ValueError("unexpected response")

    def await_delivery(self):
        stop = time.monotonic() + 18
        while time.monotonic() < stop:
            with self.lock:
                if all(row["spans"] for row in self.receipts.values()):
                    return True
            time.sleep(0.1)
        return False

    def dump(self, result):
        with self.lock:
            for row in self.receipts.values():
                print(json.dumps(row, separators=(",", ":")), flush=True)
            print(
                json.dumps(
                    {
                        "result": result,
                        "tcp": self.tcp,
                        "exports": self.exports,
                        "foreign": self.foreign,
                    }
                ),
                flush=True,
            )


def main(mode):
    import demo_pb2 as pb
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as otlp

    def connect(port):
        return grpc.insecure_channel(
            f"127.0.0.1:{port}", options=(("grpc.enable_retries", 0),)
        )

    with connect(3550) as up, connect(13550) as entry:
        services = []
        test = Trial(mode, otlp, up)
        status = "startup"
        try:
            services.append(server(grpc, 14317, {OTLP: {"Export": test.collect}}))
            endpoints = {k: partial(test.relay, k) for k in METHODS}
            services.append(
                server(
                    grpc,
                    13550,
                    {
                        HEALTH: {"Check": endpoints["Check"]},
                        CAT: {k: endpoints[k] for k in METHODS[1:]},
                    },
                )
            )
            for channel in (up, entry):
                grpc.channel_ready_future(channel).result(timeout=22)
            client = stubs(entry)
            status = "warmup"
            for group, order in enumerate(schedule()):
                if group:
                    status = "observe"
                    t = time.perf_counter_ns()
                    with socket.create_connection(("127.0.0.1", 13550), timeout=2):
                        test.tcp.append(time.perf_counter_ns() - t)
                for method in order:
                    test.call(client, pb, method, group)
                if not group:
                    if not test.await_delivery():
                        status = "warmup_export"
                        return
                    if any(
                        len(r["spans"]) != 1
                        or not r["spans"][0]["valid"]
                        or r["spans"][0]["parent"] != r["i"]
                        for r in test.receipts.values()
                    ):
                        status = "warmup_schema"
                        return
            status = "done" if test.await_delivery() else "incomplete"
        except (
            ValueError,
            KeyError,
            TimeoutError,
            OSError,
            grpc.RpcError,
            grpc.FutureTimeoutError,
        ) as e:
            status += ":" + type(e).__name__
        finally:
            for srv in reversed(services):
                srv.stop(1).wait(3)
            test.dump(status)


if __name__ == "__main__":
    main(sys.argv[1])
