"""Render a two-channel lab client and read its anonymous measurements offline."""

from __future__ import annotations

import inspect
import json
import re
from ipaddress import IPv4Address, IPv4Network
from statistics import median

from experiments.business.incident_copy import labels
from experiments.business.recommendation_probe_pod import IMAGE

COUNT = 24
PERIOD_NS = 2_300_000_000
LIMIT_NS = 100_000_000
NAME = "catalog-check"
NETWORK = IPv4Network("10.244.0.0/24")


def _worker(ips, count, period_ns):
    """Run inside the cached recommendation image. Emit no addresses or response data."""
    import json
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import demo_pb2 as pb
    import grpc
    from google.protobuf.message import DecodeError

    product = "OLJCESPC7Z"
    request = pb.GetProductRequest(id=product).SerializeToString()
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    output = threading.Lock()

    def record(side, seq, elapsed, late, ok):
        # -1: channel readiness, 0: product warmup, 1..count: timed product calls.
        with output:
            print(json.dumps([side, seq, elapsed, late, ok]), flush=True)

    def fetch(side, call, seq, due):
        start = time.monotonic_ns()
        try:
            raw = call(request, timeout=5, wait_for_ready=False)
            ok = pb.Product.FromString(raw).id == product
        except (grpc.RpcError, DecodeError, OSError, ValueError):
            # Transport and decoding errors may contain endpoint or payload data.
            ok = False
        elapsed = time.monotonic_ns() - start
        record(side, seq, elapsed, 0 if due is None else start - due, ok)
        return ok

    def connect(side, ip):
        start = time.monotonic_ns()
        channel = grpc.insecure_channel(f"ipv4:{ip}:3550", options=options)
        try:
            grpc.channel_ready_future(channel).result(timeout=8)
            ready = True
        except (grpc.FutureTimeoutError, grpc.RpcError):
            ready = False
        record(side, -1, time.monotonic_ns() - start, 0, ready)
        return channel, ready

    with ExitStack() as stack, ThreadPoolExecutor(max_workers=6) as pool:
        clients = {}
        for side, (channel, ready) in zip("AB", pool.map(connect, "AB", ips)):
            stack.callback(channel.close)
            if ready:
                clients[side] = channel.unary_unary(
                    "/hipstershop.ProductCatalogService/GetProduct"
                )
        if len(clients) != 2:
            return
        warmup = [pool.submit(fetch, s, c, 0, None) for s, c in clients.items()]
        if not all(future.result() for future in warmup):
            return
        # Use a single fixed schedule even if an earlier call is still in flight.
        origin = time.monotonic_ns()
        jobs = []
        for seq in range(1, count + 1):
            due = origin + (seq - 1) * period_ns
            while (remaining := due - time.monotonic_ns()) > 0:
                time.sleep(remaining / 1e9)
            for side, call in clients.items():
                jobs.append(pool.submit(fetch, side, call, seq, due))
        for job in jobs:
            job.result()


def pod(ns: str, stage: int, ips: tuple[str, str]) -> dict:
    """The operator must match both supplied lab addresses to the disposable Pod UIDs."""
    if (
        type(ns) is not str
        or type(stage) is not int
        or not 1 <= stage <= 9
        or type(ips) is not tuple
        or len(ips) != 2
        or any(type(ip) is not str for ip in ips)
        or ips[0] == ips[1]
    ):
        raise ValueError("expected a lab namespace, stage and two distinct Pod IPs")
    tags = {**labels(ns), "app": NAME}
    for ip in ips:
        address = IPv4Address(ip)
        # Exclude subnet, node bridge and broadcast addresses.
        if address not in NETWORK or not 2 <= address.packed[-1] <= 254:
            raise ValueError("expected a lab Pod address")
    script = inspect.getsource(_worker) + f"\n_worker({ips!r}, {COUNT}, {PERIOD_NS})\n"
    container = {
        "name": "client",
        "image": IMAGE,
        "imagePullPolicy": "Never",
        # Like catalog_boundary_pod, keep the image working directory for demo_pb2.
        "command": ["python", "-B", "-u", "-c", script],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "privileged": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "200m", "memory": "128Mi"},
            "limits": {"cpu": "200m", "memory": "128Mi"},
        },
    }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": f"{NAME}-{stage}", "namespace": ns, "labels": tags},
        "spec": {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 150,
            "terminationGracePeriodSeconds": 3,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 1000,
                "runAsGroup": 1000,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [container],
        },
    }


def _summary(values):
    ready, warmup = values.get(-1), values.get(0)
    rows = []
    good = []
    late_count = 0
    for seq, (elapsed, late, ok) in sorted(values.items()):
        if seq <= 0:
            continue
        rows.append(
            {"seq": seq, "elapsed_ms": elapsed / 1e6, "late_ms": late / 1e6, "ok": ok}
        )
        if ok:
            good.append(elapsed)
        late_count += late > LIMIT_NS
    return {
        "ready_ms": ready[0] / 1e6 if ready else None,
        "warmup_ms": warmup[0] / 1e6 if warmup else None,
        "ready_ok": bool(ready and ready[2]),
        "warmup_ok": bool(warmup and warmup[2]),
        "attempts": len(rows),
        "missed": COUNT - len(rows),
        "failed": len(rows) - len(good),
        "late": late_count,
        "max_late_ms": max((r["late_ms"] for r in rows), default=None),
        "median_ms": median(good) / 1e6 if good else None,
        "slow": sum(n > LIMIT_NS for n in good),
        "valid": bool(
            ready
            and ready[2]
            and warmup
            and warmup[2]
            and len(good) == COUNT
            and late_count == 0
        ),
        "rows": rows,
    }


def parse(text: str) -> dict:
    """A and B follow the supplied address order. Only top-level valid admits a pair."""
    sides = {"A": {}, "B": {}}
    for line in text.splitlines():
        if not line.strip():
            continue
        line = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", line)
        try:
            row = json.loads(line)
        except ValueError:
            raise ValueError("invalid client log") from None
        if not isinstance(row, list) or len(row) != 5:
            raise ValueError("unexpected client fields")
        side, seq, elapsed, late, ok = row
        if not (
            side in ("A", "B")
            and type(seq) is int
            and -1 <= seq <= COUNT
            and seq not in sides[side]
            and all(
                type(n) is int and 0 <= n <= 150_000_000_000 for n in (elapsed, late)
            )
            and (seq > 0 or late == 0)
            and type(ok) is bool
        ):
            raise ValueError("invalid client reading")
        sides[side][seq] = elapsed, late, ok
    result = {s: _summary(v) for s, v in sides.items()}
    return {"valid": all(v["valid"] for v in result.values()), **result}
