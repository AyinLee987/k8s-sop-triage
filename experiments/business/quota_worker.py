"""Fixed-rate, loopback-only recommendation reader or independent CPU load."""

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

PERIOD_NS = 930_000_000
FANOUT = 6
PRODUCTS = tuple(f"offer-{i}" for i in range(9))


def drive(batch, stop):
    # Keep the original schedule through delays, but never queue a second batch.
    planned = time.monotonic_ns()
    i = 0
    while planned < stop:
        while (delay := planned - time.monotonic_ns()) > 0:
            time.sleep(delay / 1e9)
        mono = time.monotonic_ns()
        if mono >= stop:
            return
        i += 1
        row = {"i": i, "at": time.time_ns() // 1_000_000, "mono": mono}
        row.update(batch(planned))
        row["end"] = time.time_ns() // 1_000_000
        print(json.dumps(row, separators=(",", ":")), flush=True)
        planned += PERIOD_NS


def shipper(_planned):
    start = time.process_time_ns()
    while (used := time.process_time_ns() - start) < 12_000_000:
        sum(range(1024))
    return {"cpu_us": used // 1000}


def valid(reply):
    ids = reply.product_ids
    return len(ids) == len(set(ids)) == 5 and set(ids) <= set(PRODUCTS[1:])


def reader(grpc, pb, stop):
    guard = threading.Lock()
    seen = 0

    def catalog(_request, _context):
        nonlocal seen
        with guard:
            seen += 1
        return pb.ListProductsResponse(products=[pb.Product(id=x) for x in PRODUCTS])

    def measure(planned):
        start = time.monotonic_ns()
        try:
            reply = call(request, timeout=2)
        except grpc.RpcError:
            reply = None
        elapsed = time.monotonic_ns() - start
        return (
            elapsed // 1000,
            (start - planned) // 1000,
            reply is not None and valid(reply),
        )

    def batch(planned):
        with guard:
            before = seen
        elapsed, late, ok = zip(*clients.map(measure, [planned] * FANOUT))
        with guard:
            received = seen - before
        return {
            "elapsed_us": elapsed,
            "late_us": late,
            "ok": sum(ok),
            "catalog": received,
        }

    with ThreadPoolExecutor(FANOUT) as handlers, ThreadPoolExecutor(FANOUT) as clients:
        server = grpc.server(handlers)
        method = grpc.unary_unary_rpc_method_handler(
            catalog,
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
        if server.add_insecure_port("127.0.0.1:13550") != 13550:
            raise RuntimeError("catalog port unavailable")
        server.start()
        try:
            with grpc.insecure_channel(
                "127.0.0.1:8080", options=(("grpc.enable_retries", 0),)
            ) as channel:
                grpc.channel_ready_future(channel).result(timeout=45)
                call = channel.unary_unary(
                    "/hipstershop.RecommendationService/ListRecommendations",
                    request_serializer=pb.ListRecommendationsRequest.SerializeToString,
                    response_deserializer=pb.ListRecommendationsResponse.FromString,
                )
                request = pb.ListRecommendationsRequest(
                    user_id="replay", product_ids=[PRODUCTS[0]]
                )
                if not valid(call(request, timeout=2)) or seen != 1:
                    raise RuntimeError("recommendation warmup failed")
                barrier = threading.Barrier(FANOUT, timeout=5)
                list(clients.map(lambda _: barrier.wait(), range(FANOUT)))
                drive(batch, stop)
        finally:
            server.stop(0).wait(1)


def main(role):
    # Reserve the last three seconds for one RPC deadline and server shutdown.
    stop = time.monotonic_ns() + 317_000_000_000
    if role == "shipper":
        drive(shipper, stop)
    elif role == "reader":
        import demo_pb2 as pb
        import grpc

        reader(grpc, pb, stop)
    else:
        raise SystemExit("expected reader or shipper")


if __name__ == "__main__":
    main(sys.argv[1])
