"""Render one isolated cart probe and check its anonymous measurements offline."""

from __future__ import annotations

import inspect
import json
import re

from experiments.business import catalog_live_client as catalog

COMMANDS = ("GET", "MGET", "HGET", "HMGET", "HGETALL")


def _reads(ip, commands):
    """One bounded RESP bulk reply. INFO only lists commands used since the last reset."""
    import re
    import socket
    import time

    end = time.monotonic() + 5
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:

        def limit():
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            conn.settimeout(remaining)

        def receive(n):
            limit()
            chunk = conn.recv(n)
            if not chunk:
                raise ValueError
            return chunk

        limit()
        conn.connect((ip, 6379))
        limit()
        conn.sendall(b"*2\r\n$4\r\nINFO\r\n$12\r\ncommandstats\r\n")
        header = b""
        while len(header) < 8 and not header.endswith(b"\r\n"):
            header += receive(1)
        if not re.fullmatch(rb"\$[1-9][0-9]{0,4}\r\n", header):
            raise ValueError
        size = int(header[1:-2])
        if size > 65536:
            raise ValueError
        data = bytearray()
        while len(data) < size + 2:
            data.extend(receive(size + 2 - len(data)))
    if not data.endswith(b"\r\n\r\n"):
        raise ValueError
    lines = data[:size].decode("ascii").split("\r\n")
    if lines[0] != "# Commandstats":
        raise ValueError
    counts = {}
    for line in lines[1:]:
        name, _, fields = line.partition(":")
        if not name.startswith("cmdstat_"):
            continue
        command = name[8:].upper()
        if command in commands:
            match = re.match(r"calls=([0-9]{1,19})(?:,|$)", fields)
            if not match or command in counts:
                raise ValueError
            counts[command] = int(match[1])
    # The successful warmup must already have left at least one read counter.
    if not any(counts.values()):
        raise ValueError
    return [counts.get(k, 0) for k in commands]


def _seed(channel, pb, user, product):
    """Included only in the first window, before the warmup."""
    item = pb.CartItem(product_id=product, quantity=1)
    request = pb.AddItemRequest(user_id=user, item=item).SerializeToString()
    call = channel.unary_unary("/hipstershop.CartService/AddItem")
    return call(request, timeout=5, wait_for_ready=False) == b""


def _worker(ips, stage, seed, commands, count, period_ns):
    import json
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import demo_pb2 as pb
    import grpc
    from google.protobuf.message import DecodeError

    user, product = "lab-cart-check", "OLJCESPC7Z"
    request = pb.GetCartRequest(user_id=user).SerializeToString()
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    errors = (grpc.RpcError, DecodeError, OSError, ValueError)
    ready = threading.Event()
    lock = threading.Lock()
    entries = losses = 0
    before = after = seed_ns = seed_ok = None
    rows = []

    def change(state):
        nonlocal entries, losses
        with lock:
            if state == grpc.ChannelConnectivity.READY:
                if entries == losses:
                    entries += 1
                    ready.set()
            elif entries > losses:
                losses += 1

    def fetch(seq, due):
        start = time.monotonic_ns()
        try:
            cart = pb.Cart.FromString(call(request, timeout=5, wait_for_ready=False))
            ok = (
                cart.user_id == user
                and len(cart.items) == 1
                and cart.items[0].product_id == product
                and cart.items[0].quantity == 1
            )
        except errors:
            ok = False
        elapsed = time.monotonic_ns() - start
        return seq, elapsed, 0 if due is None else start - due, ok

    def measure():
        nonlocal before, after, seed_ns, seed_ok
        if seed is not None:
            start = time.monotonic_ns()
            seed_ok = False
            try:
                seed_ok = seed(channel, pb, user, product)
            finally:
                seed_ns = time.monotonic_ns() - start
            if not seed_ok:
                return
        warmup = fetch(0, None)
        rows.append(warmup)
        if not warmup[-1]:
            return
        before = _reads(ips[1], commands)
        # Do not move subsequent deadlines when one RPC takes longer than a period.
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = []
            origin = time.monotonic_ns()
            for seq in range(1, count + 1):
                due = origin + (seq - 1) * period_ns
                while (remaining := due - time.monotonic_ns()) > 0:
                    time.sleep(remaining / 1e9)
                jobs.append(pool.submit(fetch, seq, due))
            rows.extend(job.result() for job in jobs)
        after = _reads(ips[1], commands)

    started = time.monotonic_ns()
    with grpc.insecure_channel(f"ipv4:{ips[0]}:7070", options=options) as channel:
        channel.subscribe(change, try_to_connect=True)
        connected = ready.wait(timeout=8)
        rows.append((-1, time.monotonic_ns() - started, 0, connected))
        try:
            if connected:
                call = channel.unary_unary("/hipstershop.CartService/GetCart")
                measure()
        except errors:
            # Missing warmup, seed, or Redis samples invalidate the window.
            pass
        finally:
            channel.unsubscribe(change)
    with lock:
        print(
            json.dumps([stage, seed_ns, seed_ok, entries, losses, before, after, rows]),
            flush=True,
        )


def pod(ns: str, stage: int, ips: tuple[str, str]) -> dict:
    """Use a verified disposable cart and Redis pair, in that order."""
    spec = catalog.pod(ns, stage, ips)
    spec["metadata"]["name"] = f"cart-check-{stage}"
    spec["metadata"]["labels"]["app"] = "cart-check"
    script = inspect.getsource(_reads)
    if stage == 1:
        script += inspect.getsource(_seed)
    script += inspect.getsource(_worker)
    seed = "_seed" if stage == 1 else "None"
    script += f"\n_worker({ips!r}, {stage}, {seed}, {COMMANDS!r}, {catalog.COUNT}, {catalog.PERIOD_NS})\n"
    spec["spec"]["containers"][0]["command"][-1] = script
    return spec


def _require(condition):
    if not condition:
        raise ValueError("invalid cart measurement")


def _time(n):
    return type(n) is int and 0 <= n <= 150_000_000_000


def _counts(values):
    if values is None:
        return None
    _require(
        isinstance(values, list)
        and len(values) == len(COMMANDS)
        and all(type(n) is int and 0 <= n < 2**63 for n in values)
        and any(values)
    )
    return dict(zip(COMMANDS, values, strict=True))


def parse(text: str) -> dict:
    """A valid sample requires 24 correct calls, one observed ready interval and 24 reads."""
    payload = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", text.strip())
    try:
        data = json.loads(payload)
    except ValueError:
        raise ValueError("invalid cart measurement") from None
    _require(isinstance(data, list) and len(data) == 8)
    stage, seed_ns, seed_ok, entries, losses, left, right, rows = data
    _require(type(stage) is int and 1 <= stage <= 9)
    _require(
        (seed_ns is None and seed_ok is None)
        or (stage == 1 and _time(seed_ns) and type(seed_ok) is bool)
    )
    _require(
        type(entries) is int
        and type(losses) is int
        and 0 <= losses <= entries <= losses + 1
    )
    _require(isinstance(rows, list))
    values = {}
    for row in rows:
        _require(isinstance(row, list) and len(row) == 4)
        seq, elapsed, late, ok = row
        _require(
            type(seq) is int
            and -1 <= seq <= catalog.COUNT
            and seq not in values
            and _time(elapsed)
            and _time(late)
            and (seq > 0 or late == 0)
            and type(ok) is bool
        )
        values[seq] = elapsed, late, ok
    before, after = _counts(left), _counts(right)
    delta = reads = None
    if before and after:
        delta = {k: after[k] - before[k] for k in COMMANDS}
        reads = sum(delta.values())
    redis_ok = reads == catalog.COUNT and min(delta.values()) >= 0
    channel_ok = entries == 1 and losses == 0
    result = catalog._summary(values)
    result.update(
        stage=stage,
        seed_ok=seed_ok,
        seed_ms=None if seed_ns is None else seed_ns / 1e6,
        ready_events=entries,
        ready_losses=losses,
        channel_ok=channel_ok,
        redis_before=before,
        redis_after=after,
        redis_delta=delta,
        redis_reads=reads,
        redis_ok=redis_ok,
        valid=result["valid"]
        and (stage != 1 or seed_ok is True)
        and channel_ok
        and redis_ok,
    )
    return result
