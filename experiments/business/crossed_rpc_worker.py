"""R176. A fixed unary RPC and its loopback leg, with per-attempt message timings."""


def run(role, path, ips, origin, pause, count):
    """Copied verbatim into the cached Python image. No application data in logs."""
    import json
    import os
    import re
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from ipaddress import IPv4Address, IPv4Network

    import demo_pb2 as pb
    import grpc
    from google.protobuf.message import DecodeError

    client = role in ("A", "B")
    if (
        role not in ("A", "B", "X", "Y")
        or path not in ("currency", "catalog")
        or type(count) is not int
        or count not in (3, 24)
        or type(origin) is not int
        or type(pause) is not int
        or pause not in (0, 157 if path == "currency" else 181)
    ):
        raise ValueError("invalid RPC worker")
    if client:
        if (
            origin <= 0
            or pause
            or type(ips) is not tuple
            or len(ips) != 2
            or ips[0] == ips[1]
            or not all(
                type(ip) is str
                and IPv4Address(ip) in IPv4Network("10.244.0.0/24")
                and 2 <= IPv4Address(ip).packed[-1] <= 254
                for ip in ips
            )
        ):
            raise ValueError("invalid client schedule or destinations")
    elif ips != () or origin:
        raise ValueError("invalid server arguments")

    if path == "currency":
        service, method, port = "hipstershop.CurrencyService", "Convert", 7000
        source = pb.Money(currency_code="USD", units=10)
        request = pb.CurrencyConversionRequest(
            **{"from": source, "to_code": "EUR"}
        ).SerializeToString()
    else:
        service, method, port = (
            "hipstershop.ProductCatalogService",
            "ListProducts",
            3550,
        )
        request = b""  # Serialized Empty
    route = f"/{service}/{method}"
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    token = "x-lab-attempt"
    output = threading.Lock()
    now = time.monotonic_ns

    def emit(*record):
        with output:
            print(json.dumps(record, separators=(",", ":")), flush=True)

    def valid(data):
        try:
            if path == "currency":
                money = pb.Money.FromString(data)
                return (
                    money.currency_code == "EUR"
                    and money.units > 0
                    and 0 <= money.nanos < 1_000_000_000
                )
            products = pb.ListProductsResponse.FromString(data).products
            ids = {item.id for item in products}
            return len(products) == len(ids) == 9 and "OLJCESPC7Z" in ids
        except DecodeError:
            return False

    try:
        clock = os.readlink("/proc/self/ns/time")
    except OSError:
        clock = "unknown"
    emit("clock", role, clock, now())

    def serve(backend):
        seen = set()
        guard = threading.Lock()

        def receive(data):
            return now(), data

        def forward(incoming, context):
            started = now()
            received, data = incoming
            ids = [v for k, v in context.invocation_metadata() if k == token]
            pattern = rf"[AB]{role}-([0-9]{{2}})-0([1-8])-1"
            match = re.fullmatch(pattern, ids[0]) if len(ids) == 1 else None
            if (
                not match
                or int(match[1]) > count
                or (match[1] == "00" and match[2] != "1")
            ):
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "invalid attempt")
            ident = ids[0]
            with guard:
                duplicate = ident in seen
                seen.add(ident)
            if duplicate or data != request:
                emit("server", ident, received, started, 0, 0, now(), 0, False)
                context.abort(grpc.StatusCode.INVALID_ARGUMENT, "rejected request")
            if pause and match[1] != "00":
                time.sleep(pause / 1000)
            before = now()
            try:
                reply = backend(
                    data, metadata=((token, ident),), timeout=3, wait_for_ready=False
                )
            except grpc.RpcError:
                emit("server", ident, received, started, before, now(), now(), 0, False)
                context.abort(grpc.StatusCode.UNAVAILABLE, "inner call failed")
            after = now()
            ok = valid(reply)
            return reply, (ident, received, started, before, after, now()), ok

        def send(result):
            data, stamps, ok = result
            emit("server", *stamps, now(), ok)
            return data

        handler = grpc.unary_unary_rpc_method_handler(
            forward, request_deserializer=receive, response_serializer=send
        )
        with ThreadPoolExecutor(max_workers=40) as pool:
            server = grpc.server(
                pool, options=(("grpc.max_receive_message_length", 256),)
            )
            server.add_generic_rpc_handlers(
                (grpc.method_handlers_generic_handler(service, {method: handler}),)
            )
            if server.add_insecure_port("0.0.0.0:17070") != 17070:
                raise RuntimeError("RPC worker bind failed")
            server.start()
            emit("ready", role, now())
            try:
                while True:
                    time.sleep(1)
                    emit("tick", role, now())
            finally:
                server.stop(0)

    def fetch(channel, ident, due):
        # The callable's closures belong only to this attempt on the shared channel.
        stamps = []

        def serialize(data):
            stamps.append(now())
            return data

        def deserialize(data):
            stamps.append(now())
            return data

        call = channel.unary_unary(
            route, request_serializer=serialize, response_deserializer=deserialize
        )
        started = now()
        try:
            data = call(
                request, metadata=((token, ident),), timeout=4, wait_for_ready=False
            )
            end = now()
            ok = len(stamps) == 2 and valid(data)
        except grpc.RpcError:
            end, ok = now(), False
        sent, received = (stamps + [0, 0])[:2]
        emit("client", ident, due, started, sent, received, end, ok)
        return ok

    with ExitStack() as stack:

        def connect(address):
            channel = grpc.insecure_channel(f"ipv4:{address}", options=options)
            stack.callback(channel.close)
            grpc.channel_ready_future(channel).result(timeout=20 if client else 120)
            return channel

        if not client:
            channel = connect(f"127.0.0.1:{port}")
            serve(channel.unary_unary(route))
            return

        channels = {k: connect(f"{ip}:17070") for k, ip in zip("XY", ips)}
        with ThreadPoolExecutor(max_workers=40) as pool:
            warm = [
                pool.submit(fetch, ch, f"{role}{k}-00-01-1", 0)
                for k, ch in channels.items()
            ]
            if not all(f.result() for f in warm):
                return
            emit("ready", role, now())
            jobs = []
            for batch in range(1, count + 1):
                due = origin + (batch - 1) * 2_300_000_000
                while (left := due - now()) > 0:
                    time.sleep(left / 1e9)
                for slot in range(1, 9):
                    for k in "XY" if (batch + slot + (role == "A")) % 2 else "YX":
                        ident = f"{role}{k}-{batch:02d}-{slot:02d}-1"
                        jobs.append(pool.submit(fetch, channels[k], ident, due))
            for job in jobs:
                job.result()
    emit("done", role, now())
    time.sleep(90)
