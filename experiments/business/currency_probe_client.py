"""R173. Two open-loop sets of currency conversions and separate connect timings."""

from __future__ import annotations

import inspect
import json
import re
from statistics import median

from experiments.business import catalog_live_client as cached
from experiments.business.incident_copy import require

IMAGE = cached.IMAGE
COUNT = 30
FANOUT = 8
PERIOD = 2_000_000_000
MS = 1_000_000
NAME = "currency-check"


def _worker(ips, count, fanout, period):
    import json
    import socket
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack

    import demo_pb2 as pb
    import grpc
    from google.protobuf.message import DecodeError

    source = pb.Money(currency_code="USD", units=10)
    request = pb.CurrencyConversionRequest(
        **{"from": source, "to_code": "EUR"}
    ).SerializeToString()
    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    lock = threading.Lock()
    calls = {}

    def send(side, i, j, due):
        started = time.monotonic_ns()
        try:
            if j == 0:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as conn:
                    conn.settimeout(3)
                    conn.connect((ips["AB".index(side)], 7000))
                    elapsed = time.monotonic_ns() - started
                    ok = True
            else:
                data = calls[side](request, timeout=4, wait_for_ready=False)
                elapsed = time.monotonic_ns() - started
                money = pb.Money.FromString(data)
                ok = (
                    money.currency_code == "EUR"
                    and money.units > 0
                    and 0 <= money.nanos < 10**9
                )
        except (OSError, grpc.RpcError, DecodeError):
            elapsed = time.monotonic_ns() - started
            ok = False
        late = started - due if due else 0
        with lock:
            print(json.dumps([side, i, j, elapsed, late, ok]), flush=True)
        return ok

    with ExitStack() as stack, ThreadPoolExecutor(max_workers=36) as pool:
        for side, ip in zip("AB", ips):
            channel = grpc.insecure_channel(f"ipv4:{ip}:7000", options=options)
            stack.callback(channel.close)
            grpc.channel_ready_future(channel).result(timeout=10)
            calls[side] = channel.unary_unary("/hipstershop.CurrencyService/Convert")
        warm = [pool.submit(send, k, 0, 1, None) for k in "AB"]
        if not all(f.result() for f in warm):
            return
        jobs = []
        origin = time.monotonic_ns() + 500_000_000
        for i in range(1, count + 1):
            due = origin + (i - 1) * period
            while (left := due - time.monotonic_ns()) > 0:
                time.sleep(left / 1e9)
            # Alternate who goes first. Both sides have the same due time.
            for j in range(fanout + 1):
                for side in "AB" if (i + j) % 2 else "BA":
                    jobs.append(pool.submit(send, side, i, j, due))
        for job in jobs:
            job.result()


def pod(ns, stage, ips):
    require(type(stage) is int and 1 <= stage <= 5)
    # The launcher independently checks both target UIDs and unique Pod IPs.
    config = cached.pod(ns, stage, ips)
    config["metadata"]["labels"]["app"] = NAME
    config["metadata"]["name"] = f"{NAME}-{stage}"
    c = config["spec"]["containers"][0]
    c["command"][-1] = (
        inspect.getsource(_worker) + f"\n_worker({ips!r},{COUNT},{FANOUT},{PERIOD})\n"
    )
    # This client submits 18 operations together, so avoid a low client CFS cap.
    c["resources"]["limits"]["cpu"] = "1000m"
    return config


def parse(text):
    values = []
    for line in text.splitlines():
        if line.strip():
            raw = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", line)
            values.append(json.loads(raw))
    analyze(values)
    return values


def analyze(rows):
    expect = {(0, 1)} | {(i, j) for i in range(1, COUNT + 1) for j in range(FANOUT + 1)}
    require(type(rows) is list and len(rows) == 2 * len(expect))
    groups = {"A": {}, "B": {}}
    for row in rows:
        require(type(row) is list and len(row) == 6)
        side, i, j, elapsed, late, ok = row
        require(
            side in ("A", "B") and all(type(x) is int for x in (i, j, elapsed, late))
        )
        require((i, j) in expect and (i, j) not in groups[side])
        require(
            type(ok) is bool
            and 0 < elapsed <= 150_000 * MS
            and 0 <= late <= 150_000 * MS
        )
        require(i or (late == 0 and ok))
        groups[side][i, j] = (elapsed, late, ok)
    result = {}
    for side, items in groups.items():
        require(set(items) == expect)
        result[side] = {}
        for method in ("rpc", "tcp"):
            group = [
                v for (i, j), v in items.items() if i and (j == 0) == (method == "tcp")
            ]
            good = sorted(t for t, _, ok in group if ok)
            n = len(group)
            complete = n == len(good)
            r = {
                "n": n,
                "failures": n - len(good),
                "late": sum(l > 100 * MS for _, l, _ in group),
            }
            if method == "rpc":
                r.update(
                    p50_ns=round(median(good)) if complete else None,
                    p95_ns=good[(95 * n - 1) // 100] if complete else None,
                )
            else:
                r.update(
                    slow25=sum(t > 25 * MS for t in good),
                    slow100=sum(t > 100 * MS for t in good),
                )
            result[side][method] = r
    return result
