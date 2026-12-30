"""R295 loopback relays for the two isolated checkout replicas."""

import inspect
import random

from experiments.business.checkout_probe_client import _check, direction, user


def schedule() -> dict[str, str]:
    """Shuffle each block independently, leaving connectivity and warmups untreated."""
    rng = random.Random(295)
    arms = {}
    for stage in range(4):
        for seq in (0, 1):
            arms[user(stage, seq)] = "N"
        if stage:
            for side in "AB":
                keys = [
                    user(stage, i) for i in range(2, 26) if direction(stage, i) == side
                ]
                for offset in (0, 6):
                    block = ["N", "C", "E", "R", "CE", "CR"]
                    rng.shuffle(block)
                    arms.update(zip(keys[offset : offset + 6], block, strict=True))
    return arms


def worker(schedule, side):
    """Run in the recommendation image, using the Pod namespace's mock services."""
    import hashlib
    import json
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import demo_pb2 as pb
    import grpc

    deadline = time.monotonic_ns() + 25 * 60 * 1_000_000_000
    allowed = {
        user(stage, seq): schedule[user(stage, seq)]
        for stage in range(4)
        for seq in range(26 if stage else 2)
        if direction(stage, seq) == side
    }
    recipients = {key + "@example.invalid": key for key in allowed}
    output = threading.Lock()
    seen = set()
    orders = set()
    # Milliseconds before and after the upstream call. GetCart always passes through.
    delays = {
        "EmptyCart": {"C": (185, 0), "CE": (92, 0), "CR": (92, 0)},
        "SendOrderConfirmation": {
            "E": (185, 0),
            "R": (0, 185),
            "CE": (93, 0),
            "CR": (0, 93),
        },
    }

    def pause(ms):
        if not ms:
            return 0
        start = time.monotonic_ns()
        time.sleep(ms / 1000)
        return time.monotonic_ns() - start

    def handler(channel, service, method, message):
        call = channel.unary_unary(f"/{service}/{method}")

        def relay(raw):
            request = message.FromString(raw)
            digest = ""
            if method == "SendOrderConfirmation":
                key = recipients.get(request.email)
                if not key or not request.order.order_id.strip():
                    raise ValueError("invalid test order")
                digest = hashlib.sha256(request.order.order_id.encode()).hexdigest()
            else:
                key = request.user_id
                if key not in allowed:
                    raise ValueError("invalid test cart")

            with output:
                if (key, method) in seen or (digest and digest in orders):
                    raise ValueError("duplicate test call")
                seen.add((key, method))
                if digest:
                    orders.add(digest)

            before, after = delays.get(method, {}).get(allowed[key], (0, 0))
            start = time.monotonic_ns()
            pre = pause(before)
            reply = call(raw, timeout=5, wait_for_ready=False)
            post = pause(after)
            elapsed = time.monotonic_ns() - start
            return reply, [key, method, elapsed, pre, post, digest]

        def forward(raw, context):
            try:
                reply, row = relay(raw)
                if not context.is_active():
                    raise RuntimeError("cancelled test call")
            except Exception:  # noqa: BLE001 - never log payloads or untrusted RPC errors
                # Checkout may ignore a failed RPC. Flag it without leaking payloads.
                with output:
                    print("ERROR", flush=True)
                return context.abort(grpc.StatusCode.UNAVAILABLE, "test call failed")
            with output:
                print(json.dumps(row), flush=True)
            return reply

        return grpc.unary_unary_rpc_method_handler(forward)

    endpoints = (
        (
            17070,
            "cartservice:7070",
            "hipstershop.CartService",
            {"GetCart": pb.GetCartRequest, "EmptyCart": pb.EmptyCartRequest},
        ),
        (
            15000,
            "emailservice:5000",
            "hipstershop.EmailService",
            {"SendOrderConfirmation": pb.SendOrderConfirmationRequest},
        ),
    )
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    with ThreadPoolExecutor(max_workers=2) as pool, ExitStack() as stack:
        for port, target, service, methods in endpoints:
            channel = stack.enter_context(
                grpc.insecure_channel(target, options=options)
            )
            grpc.channel_ready_future(channel).result(timeout=120)
            handlers = {
                name: handler(channel, service, name, message)
                for name, message in methods.items()
            }
            server = grpc.server(pool, options=(("grpc.so_reuseport", 0),))
            server.add_generic_rpc_handlers(
                (grpc.method_handlers_generic_handler(service, handlers),)
            )
            if server.add_insecure_port(f"127.0.0.1:{port}") != port:
                raise RuntimeError("loopback port unavailable")
            server.start()
            stack.callback(server.stop, None)
        print("READY", flush=True)
        server.wait_for_termination(
            timeout=max(0, deadline - time.monotonic_ns()) / 1e9
        )


def render(side: str) -> str:
    """Return a standalone python -B -c script with no runtime parameters."""
    if type(side) is not str or side not in ("A", "B"):
        raise ValueError("expected checkout side A or B")
    source = "\n".join(
        inspect.getsource(fn) for fn in (_check, user, direction, worker)
    )
    return (
        source
        + f"\ntry:\n    worker({schedule()!r}, {side!r})\n"
        + 'except Exception:\n    print("ERROR", flush=True)\n    raise SystemExit(1)\n'
    )
