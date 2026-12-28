"""Single-flight loopback fixture for the stock v0.10.3 recommendation image.

Only generated requests. The exporter and the two gRPC endpoints run inside
one helper process. No shell, Kubernetes API access, or external service.
"""

from __future__ import annotations

import concurrent.futures
import json
import random
import re
import secrets
import threading
import time

REC = "hipstershop.RecommendationService"
CAT = "hipstershop.ProductCatalogService"
LIST = "ListProducts"
ASK = "ListRecommendations"
TIMES = ((0, 0), (160, 0), (0, 160), (80, 80))
PRODUCTS = tuple(f"offer-{i}" for i in range(9))


def schedule():
    rand = random.Random(551228)
    for _ in range(6):
        yield from rand.sample(TIMES, len(TIMES))


def linked(row):
    """Validate the propagated parent against both sides of the RPC."""
    spans = row["spans"]
    if not (
        row["ok"]
        and len(spans) == 2
        and len(row["gateway"]) == len(row["catalog"]) == 1
    ):
        return False
    if not all(span["ok"] for span in spans):
        return False
    outer, child = sorted(spans, key=lambda s: s["kind"])
    receipt = row["catalog"][0]
    return (
        outer["kind"] == 2
        and child["kind"] == 3
        and outer["parent"] == row["parent"]
        and child["parent"] == outer["id"]
        and len({row["parent"], outer["id"], child["id"]}) == 3
        and min(row["parent"], outer["id"], child["id"]) > 0
        and receipt["sampled"]
        and receipt["trace"] == row["i"]
        and receipt["parent"] == child["id"]
        and outer["start"] <= child["start"] < child["end"] <= outer["end"]
    )


def timed_wait(ms):
    then = time.perf_counter_ns()
    if ms:
        time.sleep(ms / 1000)
    return time.perf_counter_ns() - then


def read_parent(context):
    values = [v for k, v in context.invocation_metadata() if k == "traceparent"]
    if len(values) != 1 or not re.fullmatch(
        r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", values[0]
    ):
        return "", "", False
    _, tid, parent, flags = values[0].split("-")
    return tid, parent, flags == "01"


def span_valid(span):
    attrs = {a.key: a.value for a in span.attributes}
    method, service = (ASK, REC) if span.kind == 2 else (LIST, CAT)
    expected = {"rpc.method": method, "rpc.service": service, "rpc.system": "grpc"}
    value = attrs.get("rpc.grpc.status_code")
    return (
        span.kind in (2, 3)
        and span.name.lstrip("/") == service + "/" + method
        and all(
            key in attrs and attrs[key].string_value == v for key, v in expected.items()
        )
        and value is not None
        and value.WhichOneof("value") == "int_value"
        and value.int_value == 0
        and span.status.code in (0, 1)
        and span.start_time_unix_nano > 0
        and span.end_time_unix_nano > span.start_time_unix_nano
    )


class Fixture:
    def __init__(self, pb, stub, response):
        self.pb = pb
        self.stub = stub
        self.response = response
        self.guard = threading.Lock()
        self.rows = []
        self.ids = {}
        self.names = {}
        self.batches = 0
        self.foreign = 0
        self.epoch = time.time_ns()

    def label(self, sid):
        if len(sid) != 16 or sid == "0" * 16:
            return 0
        return self.names.setdefault(sid, len(self.names) + 1)

    def collect(self, request, context):
        with self.guard:
            self.batches += 1
            for resource in request.resource_spans:
                for scope in resource.scope_spans:
                    for span in scope.spans:
                        idx = self.ids.get(span.trace_id.hex())
                        if idx is None:
                            self.foreign += 1
                            continue
                        self.rows[idx]["spans"].append(
                            {
                                "batch": self.batches,
                                "id": self.label(span.span_id.hex()),
                                "parent": self.label(span.parent_span_id.hex()),
                                "kind": span.kind,
                                "ok": span_valid(span),
                                "start": span.start_time_unix_nano - self.epoch,
                                "end": span.end_time_unix_nano - self.epoch,
                            }
                        )
        return self.response()

    def directory(self, request, context):
        tid, parent, sampled = read_parent(context)
        with self.guard:
            row = self.rows[-1]
            receipt = {
                "trace": self.ids.get(tid, -1),
                "sampled": sampled,
                "parent": self.label(parent),
            }
            row["catalog"].append(receipt)
        receipt["sleep"] = timed_wait(row["inside"])
        return self.pb.ListProductsResponse(
            products=[self.pb.Product(id=p) for p in PRODUCTS]
        )

    def relay(self, request, context):
        tid, parent, sampled = read_parent(context)
        with self.guard:
            row = self.rows[-1]
            if (
                not sampled
                or self.ids.get(tid) != row["i"]
                or self.label(parent) != row["parent"]
            ):
                raise ValueError("gateway context mismatch")
            receipt = {}
            row["gateway"].append(receipt)
        started = time.perf_counter_ns()
        response = self.stub(
            request, timeout=4, metadata=(("traceparent", f"00-{tid}-{parent}-01"),)
        )
        receipt["roundtrip"] = time.perf_counter_ns() - started
        receipt["sleep"] = timed_wait(row["outside"])
        return response

    def run(self, client, inside, outside):
        tid = secrets.token_hex(16)
        parent = secrets.token_hex(8)
        with self.guard:
            i = len(self.rows)
            self.ids[tid] = i
            row = {
                "i": i,
                "parent": self.label(parent),
                "inside": inside,
                "outside": outside,
                "gateway": [],
                "catalog": [],
                "spans": [],
                "ok": False,
            }
            self.rows.append(row)
        request = self.pb.ListRecommendationsRequest(
            user_id="replay", product_ids=[PRODUCTS[0]]
        )
        start = time.perf_counter_ns()
        reply = client(
            request, timeout=6, metadata=(("traceparent", f"00-{tid}-{parent}-01"),)
        )
        row["elapsed"] = time.perf_counter_ns() - start
        chosen = reply.product_ids
        row["ok"] = len(chosen) == len(set(chosen)) == 5 and set(chosen) <= set(
            PRODUCTS[1:]
        )

    def dump(self, status):
        with self.guard:
            for row in self.rows:
                print(json.dumps(row, separators=(",", ":")), flush=True)
            print(
                json.dumps(
                    {
                        "result": status,
                        "rows": len(self.rows),
                        "batches": self.batches,
                        "foreign": self.foreign,
                    }
                ),
                flush=True,
            )


def serve(grpc, port, service, method, request, reply, fn):
    server = grpc.server(concurrent.futures.ThreadPoolExecutor(max_workers=3))
    procedure = grpc.unary_unary_rpc_method_handler(
        fn,
        request_deserializer=request.FromString,
        response_serializer=reply.SerializeToString,
    )
    server.add_generic_rpc_handlers(
        (grpc.method_handlers_generic_handler(service, {method: procedure}),)
    )
    if server.add_insecure_port(f"127.0.0.1:{port}") != port:
        raise RuntimeError("local port unavailable")
    server.start()
    return server


def main():
    import demo_pb2 as pb
    import grpc
    from opentelemetry.proto.collector.trace.v1 import trace_service_pb2 as otlp

    def connection(port):
        return grpc.insecure_channel(
            f"127.0.0.1:{port}", options=(("grpc.enable_retries", 0),)
        )

    def call(channel):
        return channel.unary_unary(
            f"/{REC}/{ASK}",
            request_serializer=pb.ListRecommendationsRequest.SerializeToString,
            response_deserializer=pb.ListRecommendationsResponse.FromString,
        )

    with connection(8080) as upstream, connection(18080) as entry:
        fixture = Fixture(pb, call(upstream), otlp.ExportTraceServiceResponse)
        status = "startup"
        servers = []
        try:
            servers.append(
                serve(
                    grpc,
                    14317,
                    "opentelemetry.proto.collector.trace.v1.TraceService",
                    "Export",
                    otlp.ExportTraceServiceRequest,
                    otlp.ExportTraceServiceResponse,
                    fixture.collect,
                )
            )
            servers.append(
                serve(
                    grpc,
                    13550,
                    CAT,
                    LIST,
                    pb.Empty,
                    pb.ListProductsResponse,
                    fixture.directory,
                )
            )
            servers.append(
                serve(
                    grpc,
                    18080,
                    REC,
                    ASK,
                    pb.ListRecommendationsRequest,
                    pb.ListRecommendationsResponse,
                    fixture.relay,
                )
            )
            for channel in (entry, upstream):
                grpc.channel_ready_future(channel).result(timeout=20)
            time.sleep(1.5)
            status = "preflight"
            fixture.run(call(entry), 0, 0)
            limit = time.monotonic() + 20
            while time.monotonic() < limit:
                with fixture.guard:
                    if linked(fixture.rows[0]):
                        break
                time.sleep(0.2)
            else:
                return
            status = "batch"
            for inside, outside in schedule():
                fixture.run(call(entry), inside, outside)
            time.sleep(20)
            status = "complete"
        except (
            grpc.RpcError,
            grpc.FutureTimeoutError,
            RuntimeError,
            ValueError,
            OSError,
        ) as exc:
            status += "-" + type(exc).__name__
        finally:
            for server in servers:
                server.stop(1).wait(2)
            fixture.dump(status)
        time.sleep(60)


if __name__ == "__main__":
    main()
