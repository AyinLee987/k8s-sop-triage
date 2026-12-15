"""Reproduce overlapping cart updates through real loopback HTTP and gRPC. Synthetic sessions only."""

from __future__ import annotations

import argparse
import http.client
import json
import re
import secrets
import shutil
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

from triage.business_probe import (
    DEFAULT_PRODUCT,
    MAX_BYTES,
    _checkout_form,
    _Page,
    _target,
)

from . import post_order, runtime, upstream


# Interleave Add's read/write with checkout read, clear and intermediate page read.
# Neither chain may violate its own order. Hold the add response until after the page read.
def schedules():
    for a, b in combinations(range(5), 2):
        steps = iter("CDE")
        yield "".join("A" if i == a else "B" if i == b else next(steps) for i in range(5))


PAIRS = ((2, 1), (1, 2), (4, 2))
GATES = {case: f"S{case}" for case in schedules()}
# A serial add and an intentionally larger request matching the stale cart's final quantity.
GATES.update(serial=None, larger="SCDEAB")
GET = ("GET", "/cart")
ADD = ("POST", "/cart")
ORDER = ("POST", "/cart/checkout")


def install(root: Path):
    """Only change the dependency wiring in the disposable in-memory service."""
    folder = root / upstream.CART
    startup = folder / "Startup.cs"
    for path in (startup, folder / "cartstore/RedisCartStore.cs"):
        if sha256(path.read_bytes()).hexdigest() != upstream.LOCK[path.relative_to(root).as_posix()]:
            raise ValueError("expected an unmodified cart service")
    anchor = "services.AddDistributedMemoryCache();\n                "
    upstream._replace(
        startup,
        anchor + "services.AddSingleton<ICartStore, RedisCartStore>();",
        anchor
        + "services.AddSingleton<ICartStore>(provider => new RaceStore("
        + "provider.GetRequiredService<Microsoft.Extensions.Caching.Distributed.IDistributedCache>()));",
    )
    for item in ("Probe.cs", "CartRace.cs"):
        shutil.copyfile(upstream.HERE / "overlay" / item, folder / "cartstore" / item)


def _post(port, session, *, quantity=None, product=DEFAULT_PRODUCT):
    """Place one local request. Never follow the add redirect or retry a transaction."""
    adding = quantity is not None
    path = ADD[1] if adding else ORDER[1]
    form = {"product_id": product, "quantity": quantity} if adding else _checkout_form()
    headers = {
        "Cookie": f"shop_session-id={session}; shop_currency=USD",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=9)
    try:
        conn.request("POST", path, urlencode(form), headers)
        response = conn.getresponse()
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES or response.length:
            raise RuntimeError("invalid HTTP body")
        if adding:
            if response.status != 302 or response.getheader("Location") != "/cart":
                raise RuntimeError("add failed")
        else:
            html = body.decode("utf8")
            if (
                response.status != 200
                or re.findall(r"\bsession-id:\s*([0-9a-f-]+)", html) != [session]
                or not _Page(html).total(order=True)
            ):
                raise RuntimeError("checkout failed")
    finally:
        conn.close()


def _cart(port, session):
    rows = post_order._read_cart(port, session)
    if not rows:
        return 0
    if len(rows) != 1 or rows[0][0] != DEFAULT_PRODUCT or not 1 <= rows[0][1] <= 10:
        raise ValueError("unexpected item")
    return rows[0][1]


def _run(port, control, session, gate, initial, delta):
    blocked, release = (Path(str(control) + ext) for ext in (".blocked", ".release"))
    if any(p.exists() or p.is_symlink() for p in (control, blocked, release)):
        raise ValueError("unexpected control file")
    if _cart(port, session):
        raise ValueError("session already used")
    _post(port, session, quantity=initial)
    before = _cart(port, session)
    if before != initial:
        raise ValueError("initial cart mismatch")
    if gate is None:
        _post(port, session)
        middle = _cart(port, session)
        _post(port, session, quantity=delta)
    else:
        with control.open("x", encoding="ascii") as stream:
            stream.write(f"{gate} {int(time.time())}")
        try:
            with ThreadPoolExecutor(max_workers=1) as worker:
                add = worker.submit(_post, port, session, quantity=delta)
                try:
                    deadline = time.monotonic() + 5
                    while not blocked.is_file():
                        if add.done() or time.monotonic() >= deadline:
                            raise RuntimeError("did not reach the requested cache boundary")
                        time.sleep(0.005)
                    _post(port, session)
                    middle = _cart(port, session)
                    if add.done():
                        raise RuntimeError("add returned before barrier release")
                finally:
                    release.touch(exist_ok=False)
                add.result(timeout=10)
        finally:
            for path in (control, blocked, release):
                path.unlink(missing_ok=True)
    return [before, middle, _cart(port, session)]


def request_order(overlap):
    calls = [GET, ADD, GET, *([ADD, ORDER, GET] if overlap else [ORDER, GET, ADD]), GET]
    expected = (
        [1, -1, 2, -2, 3, -3, 4, 5, -5, 6, -6, -4, 7, -7]
        if overlap
        else [value for i in range(1, 8) for value in (i, -i)]
    )
    return calls, expected


def _front(records, session, overlap, initial, delta):
    """Pair each frontend start and completion. Check both arguments from the add log."""
    calls, expected = request_order(overlap)
    starts, complete, args, placed = {}, [], [], []
    order = []
    for r in records:
        req = r.get("http.req.id")
        route = (r.get("http.req.method"), r.get("http.req.path"))
        if r.get("session") != session or not isinstance(req, str) or not req.strip():
            raise ValueError("unmatched frontend event")
        message = r["message"]
        if message == "request started":
            if req in starts or len(starts) >= len(calls) or calls[len(starts)] != route:
                raise ValueError("unexpected frontend start")
            starts[req] = len(starts) + 1
            order.append(starts[req])
            continue
        num = starts.get(req)
        if num is None or num in complete or route != calls[num - 1]:
            raise ValueError("event outside request")
        if message == "request complete":
            status = r.get("http.resp.status")
            if type(status) is not int or status != (302 if route == ADD else 200):
                raise ValueError("unexpected HTTP response")
            complete.append(num)
            order.append(-num)
        elif message == "adding to cart":
            if (
                route != ADD
                or r.get("product") != DEFAULT_PRODUCT
                or type(r.get("quantity")) is not int
                or num != len(starts)
            ):
                raise ValueError("invalid add parameters")
            args.append((num, r["quantity"]))
        elif message == "order placed":
            placed.append(num)
        elif (message, route) not in (("view user cart", GET), ("placing order", ORDER)):
            raise ValueError("unexpected frontend record")
    if (
        order != expected
        or args != [(2, initial), (4 if overlap else 6, delta)]
        or placed != [5 if overlap else 4]
    ):
        raise ValueError("unexpected order or request arguments")
    return {"routes": [" ".join(pair) for pair in calls], "sequence": order, "added": [v for _, v in args]}


def returns(middle, after):
    """Public RPC projection with no session IDs. The fixture logs completions only."""
    expected = []
    for label in [0, "add", 1, 1, "charge", "clear", "email", int(bool(middle)), "add", int(bool(after))]:
        names = {
            "add": "cartservice.AddItem",
            "charge": "paymentservice.Charge",
            "clear": "cartservice.EmptyCart",
            "email": "emailservice.SendOrderConfirmation",
        }
        row = {"status": "OK", "method": names.get(label, "cartservice.GetCart")}
        if type(label) is int:
            row["lines"] = label
        expected.append(row)
    return expected


def _rpc(records, used, paid, middle, after):
    """The fixture logs each RPC on return. Check one confirmed order and one simulated charge."""
    rpc = [r for r in records if "method" in r]
    quantity = [r["quantity"] for r in records if r.get("kind") == "order_quantity"]
    charge = [r for r in records if r.get("kind") == "charge"]
    if not rpc or len(quantity) != 1 or type(quantity[0]) is not int or quantity[0] != paid or len(charge) != 1:
        raise ValueError("inconsistent order lines or charge count")
    billed = charge[0]
    pay = records.index(billed)
    lines = next(i for i, r in enumerate(records) if r.get("kind") == "order_quantity")
    # The simulated payment records the amount, then returns. The email fixture observes
    # the receipt after the cart has been cleared but before returning confirmation.
    if (
        pay + 1 >= len(records)
        or records[pay + 1].get("method") != "paymentservice.Charge"
        or [r["method"] for r in records[:lines] if "method" in r][-2:]
        != ["paymentservice.Charge", "cartservice.EmptyCart"]
        or next((r["method"] for r in records[lines:] if "method" in r), None)
        != "emailservice.SendOrderConfirmation"
    ):
        raise ValueError("untied charge or receipt")
    # Fixed demo pricing in the local fixture, unrelated to the user's model account.
    if (
        billed.get("currency") != "USD"
        or any(type(billed.get(k)) is not int for k in ("units", "nanos"))
        or not 0 <= billed["nanos"] < 1_000_000_000
        or billed["units"] * 1_000_000_000 + billed["nanos"] != (517 * paid + 200) * 10_000_000
    ):
        raise ValueError("unexpected simulated charge")
    user = rpc[0].get("session")
    if type(user) is not int or user <= 0 or user in used:
        raise ValueError("reused cart identity")
    expected = returns(middle, after)
    for row in expected:
        if str(row["method"]).startswith("cartservice."):
            row["session"] = user
    if rpc != expected or any(type(r.get(k, 0)) is not int for r in rpc for k in ("session", "lines")):
        raise ValueError("unexpected RPC return sequence")
    used.add(user)
    return [{k: v for k, v in r.items() if k != "session"} for r in rpc]


def _model(case, initial, delta, mode="baseline"):
    """A sequential specification of each *cache operation*, never a source of observed counts."""
    if mode not in ("baseline", "add", "subtract", "both"):
        raise ValueError("unknown commit treatment")
    code = GATES[case]
    steps = code[1:] if code else "CDEAB"
    expected = [
        ("get", "read", 0, 0, 0),
        ("add", "read", 0, 0, initial),
        ("add", "write", 1, initial, initial),
        ("get", "read", 1, initial, 0),
    ]
    v, n = 1, initial
    paid = None
    for entry in steps:
        if entry == "A":
            snapshot = n
            expected.append(("add", "read", v, n, delta))
        elif entry == "B":
            v, n = v + 1, (n if mode in ("add", "both") else snapshot) + delta
            expected.append(("add", "write", v, n, delta))
        elif entry == "D":
            if paid is None:
                raise ValueError("checkout must read the order before cleanup")
            v, n = v + 1, n - paid if mode in ("subtract", "both") else 0
            expected.append(("empty", "write", v, n, 0))
        else:
            if entry == "C":
                paid = n
            else:
                middle = n
            expected.append(("get", "read", v, n, 0))
    expected.append(("get", "read", v, n, 0))
    return expected, paid, middle, n


def _storage(rows, session, case, initial, delta, mode="baseline"):
    """Verify the observed schedule. Discard private join keys before exporting evidence."""
    key = sha256(session.encode()).hexdigest().upper()
    observed = []
    for r in rows:
        if (
            set(r) != {"op", "action", "version", "lines", "quantity", "delta", "correlation"}
            or r["correlation"] != key
            or any(type(r[k]) is not int for k in ("version", "lines", "quantity", "delta"))
            or r["lines"] != int(r["quantity"] > 0)
        ):
            raise ValueError("unexpected cache event")
        observed.append((r["op"], r["action"], r["version"], r["quantity"], r["delta"]))

    expected, _, _, _ = _model(case, initial, delta, mode)
    if expected != observed:
        raise ValueError("cache operation or version mismatch")
    return [{k: v for k, v in r.items() if k != "correlation"} for r in rows]


def exercise(url, control, events, *, mode="baseline", used=None):
    host, port = _target(url, True)
    if host != "127.0.0.1":
        raise ValueError("loopback only")
    front, store = events.parent / "front.log", Path(str(control) + ".race")
    if (not used and store.exists()) or store.is_symlink():
        raise ValueError("expected an unused cache monitor")
    samples = []
    if used is None:
        used = set()
    previous = len(used)
    for initial, requested in PAIRS:
        cases = list(GATES)
        secrets.SystemRandom().shuffle(cases)
        for case in cases:
            delta = initial + requested if case == "larger" else requested
            session = "b05e0001" + str(uuid.uuid4())[8:]
            offsets = [p.stat().st_size if p.exists() else 0 for p in (front, events, store)]
            gate = GATES[case]
            pages = _run(port, control, session, gate, initial, delta)
            _, paid, middle, after = _model(case, initial, delta, mode)
            if pages != [initial, middle, after]:
                raise RuntimeError("unexpected cart result")
            deadline = time.monotonic() + 2
            while True:
                raw = post_order._rows(front, offsets[0], pending=True)
                if sum(r.get("message") == "request complete" for r in raw) >= 7:
                    break
                if time.monotonic() > deadline:
                    raise RuntimeError("missing request completion")
                time.sleep(0.01)
            http = _front(raw, session, gate is not None, initial, delta)
            rows = post_order._rows(events, offsets[1])
            rpc = _rpc(rows, used, paid, middle, after)
            observed_units = next(r["quantity"] for r in rows if r.get("kind") == "order_quantity")
            cache = _storage(post_order._rows(store, offsets[2]), session, case, initial, delta, mode)
            samples.append(
                {
                    "case": case,
                    "pages": pages,
                    "paid_units": observed_units,
                    "http": http,
                    "rpc": rpc,
                    "cache": cache,
                }
            )
    return {
        "revision": upstream.REVISION,
        "orders": len(used) - previous,
        "samples": sorted(samples, key=lambda s: (s["pages"][0], s["case"])),
    }


def verify(source):
    """Hash-check a local source tree and use only cached builds and loopback listeners."""
    with TemporaryDirectory(prefix="boutique-cart-race-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, Path(source).resolve(strict=True))
        install(root)
        runtime.offline_build(root)
        control, events = root / "probe.control", root / "events.jsonl"
        with runtime.services(root, control, events, amounts=True) as url:
            return exercise(url, control, events)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.source), separators=(",", ":")))
