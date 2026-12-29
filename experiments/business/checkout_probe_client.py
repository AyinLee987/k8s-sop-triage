"""Render the single-flight order probe for an isolated Online Boutique copy."""

from __future__ import annotations

import inspect
import json
import re
from ipaddress import IPv4Address

from experiments.business import catalog_live_client as catalog

PERIOD_NS = 2_600_000_000
COUNT = 24
NAME = "checkout-check"


def _check(stage, seq):
    if (
        type(stage) is not int
        or not 0 <= stage <= 13
        or type(seq) is not int
        or not 0 <= seq < (2 if stage == 0 else 26)
    ):
        raise ValueError("invalid checkout position")


def user(stage, seq):
    """One fresh synthetic identity for each warmup, connectivity and timed order."""
    _check(stage, seq)
    return f"lab-check-{stage:02d}-{seq:02d}"


def direction(stage, seq):
    _check(stage, seq)
    return "BA"[(stage + seq) % 2]


def _worker(ips, stage, period_ns, *, clocked=False):
    import json
    import time
    from contextlib import ExitStack
    from datetime import date

    import demo_pb2 as pb
    import grpc
    from google.protobuf.message import DecodeError

    options = (("grpc.enable_retries", 0), ("grpc.enable_http_proxy", 0))
    product = "OLJCESPC7Z"
    # Fixed public demo fixture from microservices-demo v0.3.8, src/loadgenerator/locustfile.py.
    # This worker has no inputs for customer, address, card, or external endpoint data.
    card = pb.CreditCardInfo(
        credit_card_number="4432-8015-6152-0454".replace("-", ""),
        credit_card_cvv=123,
        credit_card_expiration_month=12,
        credit_card_expiration_year=date.today().year + 1,
    )
    address = pb.Address(
        street_address="1 Demo Street",
        city="Demo",
        state="ZZ",
        country="United States",
        zip_code=90000,
    )
    orders = set()
    ready = [None, None, None]
    rows = []
    clocks = []
    errors = (grpc.RpcError, grpc.FutureTimeoutError, DecodeError, OSError, ValueError)

    def visit(seq, due):
        side = direction(stage, seq)
        key = user(stage, seq)
        cart = pb.AddItemRequest(
            user_id=key, item=pb.CartItem(product_id=product, quantity=1)
        ).SerializeToString()
        order = pb.PlaceOrderRequest(
            user_id=key,
            user_currency="USD",
            email=key + "@example.invalid",
            address=address,
            credit_card=card,
        ).SerializeToString()
        if due is not None:
            while (remaining := due - time.monotonic_ns()) > 0:
                time.sleep(remaining / 1e9)
        # The scheduled start is AddItem. Its latency is separate from PlaceOrder.
        start = time.monotonic_ns()
        try:
            added = add(cart, timeout=5, wait_for_ready=False) == b""
        except errors:
            added = False
        add_ns = time.monotonic_ns() - start
        elapsed, ok = None, False
        if added:
            invoke = place[side]
            try:
                if clocked:
                    m0 = time.monotonic_ns()
                    w0 = time.time_ns()
                m1 = time.monotonic_ns()
                try:
                    raw = invoke(order, timeout=6, wait_for_ready=False)
                finally:
                    m2 = time.monotonic_ns()
                    if clocked:
                        w1 = time.time_ns()
                        m3 = time.monotonic_ns()
                        clocks.append([m1 - m0, w0, m1, m2, w1, m3 - m2])
                    elapsed = m2 - m1
                result = pb.PlaceOrderResponse.FromString(raw).order
                ok = bool(
                    result.order_id.strip()
                    and result.order_id not in orders
                    and len(result.items) == 1
                    and result.items[0].item.product_id == product
                    and result.items[0].item.quantity == 1
                )
                if ok:
                    orders.add(result.order_id)
            except errors:
                # A partial sample or RPC failure stops this phase at this order.
                pass
        rows.append([seq, side, 0 if due is None else start - due, add_ns, elapsed, ok])
        return ok

    try:
        with ExitStack() as stack:
            channels = []
            for i, (ip, port) in enumerate(zip(ips, (7070, 5050, 5050))):
                begin = time.monotonic_ns()
                channel = stack.enter_context(
                    grpc.insecure_channel(f"ipv4:{ip}:{port}", options=options)
                )
                grpc.channel_ready_future(channel).result(timeout=8)
                ready[i] = time.monotonic_ns() - begin
                channels.append(channel)
            add = channels[0].unary_unary("/hipstershop.CartService/AddItem")
            place = {
                side: channel.unary_unary("/hipstershop.CheckoutService/PlaceOrder")
                for side, channel in zip("AB", channels[1:])
            }
            if visit(0, None) and visit(1, None) and stage:
                origin = time.monotonic_ns()
                for seq in range(2, 26):
                    if not visit(seq, origin + (seq - 2) * period_ns):
                        break
    except errors:
        # RPC errors can contain customer or endpoint data. Only emit the partial record.
        pass
    payload = [stage, ready, rows]
    output = {"payload": payload, "clocks": clocks} if clocked else payload
    print(json.dumps(output, separators=(",", ":")), flush=True)


def pod(
    ns: str, stage: int, ips: tuple[str, str, str], *, clocked: bool = False
) -> dict:
    """Verify ownership and mock-only routing before use. Clocked output is host-only."""
    _check(stage, 0)
    if (
        type(clocked) is not bool
        or type(ips) is not tuple
        or len(ips) != 3
        or any(type(ip) is not str for ip in ips)
        or len(set(ips)) != 3
    ):
        raise ValueError("expected three distinct lab Pod addresses")
    # The common template validates the first two targets and the namespace.
    spec = catalog.pod(ns, 1, ips[:2])
    third = IPv4Address(ips[2])
    if third not in catalog.NETWORK or not 2 <= third.packed[-1] <= 254:
        raise ValueError("expected a lab Pod address")
    spec["metadata"]["name"] = f"{NAME}-{stage}"
    spec["metadata"]["labels"]["app"] = NAME
    script = "\n".join(
        inspect.getsource(fn) for fn in (_check, user, direction, _worker)
    )
    mode = ", clocked=True" if clocked else ""
    script += f"\n_worker({ips!r}, {stage}, {PERIOD_NS}{mode})\n"
    spec["spec"]["containers"][0]["command"][-1] = script
    return spec


def _require(condition):
    if not condition:
        raise ValueError("invalid checkout measurement")


def _time(value):
    return type(value) is int and 0 <= value <= 150_000_000_000


def parse(text: str) -> dict:
    """Decode [stage, [cart, A, B], [[seq, side, lateness, add, RPC, ok], ...]] in ns."""
    line = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", text.strip())
    try:
        data = json.loads(line)
    except ValueError:
        raise ValueError("invalid checkout measurement") from None
    _require(type(data) is list and len(data) == 3)
    stage, ready, records = data
    _check(stage, 0)
    _require(
        type(ready) is list
        and len(ready) == 3
        and all(t is None or _time(t) for t in ready)
    )
    _require(type(records) is list)
    rows = []
    previous = 0
    for i, row in enumerate(records):
        _require(type(row) is list and len(row) == 6)
        seq, side, late, add, elapsed, ok = row
        _require(
            seq == i
            and side == direction(stage, seq)
            and _time(late)
            and (seq >= 2 or late == 0)
            and _time(add)
            and type(ok) is bool
            and (_time(elapsed) or (not ok and elapsed is None))
        )
        if seq >= 2:
            start = (seq - 2) * PERIOD_NS + late
            _require(start >= previous)
            previous = start + add + (elapsed or 0)
        rows.append(
            {
                "seq": seq,
                "side": side,
                "late_ms": late / 1e6,
                "add_ms": add / 1e6,
                "elapsed_ms": None if elapsed is None else elapsed / 1e6,
                "ok": ok,
            }
        )
    # Stage zero has two connectivity checks and no timed requests.
    timed = rows[2:]
    measured = timed if stage else rows
    count = COUNT if stage else 2
    late_count = sum(r["late_ms"] > 100 for r in timed)
    return {
        "stage": stage,
        "valid": None not in ready
        and len(rows) == (count + 2 if stage else 2)
        and all(r["ok"] for r in rows)
        and late_count == 0,
        "ready_ms": {
            k: None if t is None else t / 1e6
            for k, t in zip(("cart", "A", "B"), ready, strict=True)
        },
        "attempts": len(measured),
        "missed": count - len(measured),
        "failed": sum(not r["ok"] for r in measured),
        "late": late_count,
        "max_late_ms": max((r["late_ms"] for r in timed), default=None),
        "warmup": rows[:2],
        "rows": timed,
    }
