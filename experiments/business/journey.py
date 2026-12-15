"""Replay a pinned Locust task against the loopback Online Boutique business lab."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.business_probe import _target
from triage.holmes_io import parse_object

from . import cart_race, post_order, runtime, upstream
from .amount import cents
from .lab import _write
from .overlay import journey_client

ARMS = {
    "normal": None,
    "view_failure": "Jview",
    "view_wait": "Jslow",
    "before_write": "Jbefore",
    "after_write": "Jafter",
}


def install(root, variant):
    """Add the test double and, optionally, a check in the disposable checkout service."""
    if variant not in ("as_is", "reject_empty"):
        raise ValueError("unknown loopback variant")
    checkout = root / upstream.CHECKOUT
    fixture = checkout / "fixture"
    overlay = upstream.HERE / "overlay"
    target = fixture / "main.go"
    if (
        'fmt.Sprintf("127.0.0.1:%s", port)' not in (checkout / "main.go").read_text(encoding="utf8")
        or target.read_bytes() != (overlay / "fixture.go").read_bytes()
    ):
        raise ValueError("expected a fresh local lab")
    if variant == "reject_empty":
        anchor = "orderItems, err := cs.prepOrderItems(ctx, cartItems, userCurrency)"
        upstream._replace(
            checkout / "main.go",
            anchor,
            'if len(cartItems) == 0 { return out, fmt.Errorf("empty cart") }\n\t' + anchor,
        )
    for name in ("guard.go", "journey_gate.go", "journey_gate_test.go"):
        shutil.copyfile(overlay / name, fixture / name)
    upstream._replace(target, "sessions map[string]int", "sessions map[string]int\n\tjourney map[string]string")
    upstream._replace(
        target,
        "srv := grpc.NewServer()",
        'if err := os.Setenv("BOUTIQUE_PROBE_CONTROL", "probe.control"); err != nil { log.Fatal(err) }\n'
        + "\tsrv := grpc.NewServer(grpc.UnaryInterceptor(f.journeyGate))",
    )
    # Product price alone cannot distinguish the new SKU from the previous one.
    anchor = '"quantity": line.GetItem().GetQuantity()'
    upstream._replace(target, anchor, anchor + ', "product": line.GetItem().GetProductId()')
    subprocess.run(
        ["go", "test", "-mod=readonly", "-buildvcs=false", "-count=1", "-timeout=30s", "./fixture"],
        cwd=checkout,
        check=True,
        timeout=240,
    )


def _prepare(source, root):
    path = source / "src/loadgenerator"
    for name, digest in (("locustfile.py", journey_client.SCRIPT), ("requirements.txt", journey_client.LOCK)):
        content = (path / name).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("unexpected loadgenerator source")
        (root / name).write_bytes(content)


def _client(root, python, origin, session, task, stop):
    host, port = _target(origin, True)
    if host != "127.0.0.1" or port < 1024:
        raise ValueError("expected a temporary loopback frontend")
    env = {
        k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATH") if k in os.environ
    }
    child = subprocess.run(
        [python, "-I", "-B", "-X", "utf8", Path(journey_client.__file__).resolve()],
        cwd=root,
        env=env,
        timeout=30,
        input=json.dumps({"port": port, "session": session, "task": task, "stop_after_error": stop}).encode(
            "ascii"
        ),
        capture_output=True,
        check=False,
    )
    if child.returncode:
        raise RuntimeError("Locust worker failed, check the pinned local Python environment")
    return parse_object(child.stdout)


def _lines(path, offset):
    with path.open("rb") as stream:
        stream.seek(offset)
        return [parse_object(line) for line in stream if line.startswith(b"{")]


def _request(root, python, origin, task, arm, *, stop=False, previous=False):
    control, events, front = root / "probe.control", root / "events.jsonl", root / "front.log"
    session = "b05e0001" + str(uuid.uuid4())[8:]
    host, port = _target(origin, True)
    if host != "127.0.0.1" or port < 1024:
        raise ValueError("expected a temporary loopback frontend")
    if previous:
        cart_race._post(port, session, quantity=1)
        if post_order._read_cart(port, session) != [("OLJCESPC7Z", 1)]:
            raise ValueError("earlier basket did not persist")
    mark, position = events.stat().st_size, front.stat().st_size
    if arm:
        control.write_text(f"{arm} {int(time.time())}", encoding="ascii")
    try:
        observed = _client(root, python, origin, session, task, stop)
    finally:
        control.unlink(missing_ok=True)
    logs = _lines(front, position)
    history = _lines(events, mark)
    remaining = post_order._read_cart(port, session)
    if remaining not in ([], [("OLJCESPC7Z", 1)], [("0PUK6V6EV0", 2)]):
        raise ValueError("unexpected remaining items")
    return observed, [x for x in logs if x.get("session") == session], history, sum(q for _, q in remaining)


def _duration(value):
    if type(value) not in (int, float) or not 0 <= value < 30_000:
        raise ValueError("invalid local duration")
    return value


def _http(front):
    """Require paired requests with a consistent source before dropping their identifiers."""
    starts = {}
    completed = []
    for row in front:
        msg = row.get("message")
        if msg in ("adding to cart", "placing order"):
            path = "/cart" if msg == "adding to cart" else "/cart/checkout"
            if starts.get(row.get("http.req.id")) != ("POST", path):
                raise ValueError("unmatched task action")
        if msg not in ("request started", "request complete"):
            continue
        route = row.get("http.req.path")
        if route == f"/product/{_CURRENT}":
            route = "/product"
        method = row.get("http.req.method")
        if (method, route) not in (
            ("GET", "/product"),
            ("POST", "/cart"),
            ("GET", "/cart"),
            ("POST", "/cart/checkout"),
        ):
            raise ValueError("unexpected request in test session")
        key = row.get("http.req.id")
        if not isinstance(key, str) or not key:
            raise ValueError("missing request id")
        if msg == "request started":
            if key in starts or len(completed) != len(starts):
                raise ValueError("duplicate start")
            starts[key] = (method, route)
            continue
        if starts.get(key) != (method, route):
            raise ValueError("mismatched response")
        starts[key] = None
        status = row.get("http.resp.status")
        if type(status) is not int or status not in (200, 302, 500):
            raise ValueError("unexpected response")
        completed.append(
            {
                "method": method,
                "route": route,
                "status": status,
                "ms": _duration(row["http.resp.took_ms"]),
            }
        )
    if len(completed) != len(starts) or any(starts.values()):
        raise ValueError("missing response")
    return completed


def _generator(raw):
    requests = []
    for row in raw["requests"]:
        if (
            (row["method"], row["route"])
            not in (("GET", "/product"), ("POST", "/cart"), ("POST", "/cart/checkout"))
            or type(row["status"]) is not int
            or row["status"] not in (200, 500)
            or type(row["error"]) is not bool
            or row["error"] != (row["status"] >= 400)
        ):
            raise ValueError("unexpected Locust request or status")
        requests.append(
            {
                "method": row["method"],
                "route": row["route"],
                "status": row["status"],
                "ms": _duration(row["ms"]),
                "error": row["error"],
            }
        )
    return requests


_CURRENT = "0PUK6V6EV0"
_EARLIER = "OLJCESPC7Z"
_MARKER = {
    "before_write": "journey.before",
    "after_write": "journey.after",
    "view_failure": "journey.view",
    "view_wait": "journey.slow",
}


def _rpc(events):
    """Keep synthetic action boundaries. Numeric session labels never leave the verifier."""
    observed = []
    session = None
    for event in events:
        method = event.get("method")
        if method is None:
            if event.get("kind") not in (
                "catalog",
                "shipping",
                "charge",
                "order_unit",
                "order_quantity",
                "order_shipping",
            ):
                raise ValueError("unknown fixture record")
            continue
        scoped = method.startswith(("cartservice.", "journey."))
        if scoped:
            label = event.get("session")
            if type(label) is not int or label < 1 or (session is not None and label != session):
                raise ValueError("mixed or missing session")
            session = label
        elif "session" in event:
            raise ValueError("unexpected session label")
        lines = event.get("lines")
        if "lines" in event and type(lines) is not int:
            raise ValueError("invalid cart line count")
        observed.append((method, event["status"], lines))
    return observed


def _receipt(events):
    """Read the checkout result independently of the HTTP response and fault selection."""
    values = {}
    for event in events:
        kind = event.get("kind")
        if kind is None or kind in ("catalog", "shipping"):
            continue
        if kind in values:
            raise ValueError("multiple items, orders or charges")
        if kind == "order_quantity":
            qty = event["quantity"]
            if type(qty) is not int or qty <= 0:
                raise ValueError("invalid receipt quantity")
            values[kind] = qty
            values["item"] = {_CURRENT: "requested", _EARLIER: "earlier"}[event["product"]]
        else:
            values[kind] = cents(event)
    if not values:
        return None
    keys = {"charge", "order_shipping"}
    if values.keys() not in (keys, keys | {"order_unit", "order_quantity", "item"}):
        raise ValueError("incomplete receipt")
    qty = values.get("order_quantity", 0)
    if values["charge"] != values["order_shipping"] + qty * values.get("order_unit", 0):
        raise ValueError("total does not match the receipt")
    return {
        "item": values.get("item"),
        "units": qty,
        "shipping_cents": values["order_shipping"],
        "charge_cents": values["charge"],
    }


def _verify_actions(front, client, server, task, arm, stop, reject, previous):
    additions = [(f.get("product"), f.get("quantity")) for f in front if f["message"] == "adding to cart"]
    if additions != [(_CURRENT, 2)]:
        raise ValueError("unexpected requested basket")
    failed = arm in ("before_write", "after_write", "view_failure")
    view = arm not in ("before_write", "after_write")
    submitted = task == "checkout" and not (stop and failed)
    refused = reject and arm == "before_write" and not previous
    product = ("GET", "/product", 200)
    expected_client = [product, ("POST", "/cart", 500 if failed else 200)]
    expected_server = [product, ("POST", "/cart", 302 if view else 500)]
    if view:
        expected_server.append(("GET", "/cart", 500 if failed else 200))
    if submitted:
        order = ("POST", "/cart/checkout", 500 if refused else 200)
        expected_client.append(order)
        expected_server.append(order)
    for rows, expected in [(client, expected_client), (server, expected_server)]:
        if [(r["method"], r["route"], r["status"]) for r in rows] != expected:
            raise ValueError("unexpected request sequence")
    if sum(f["message"] == "placing order" for f in front) != int(submitted):
        raise ValueError("unexpected order attempt")
    if arm == "view_wait" and min(server[2]["ms"], client[1]["ms"]) < 219:
        raise ValueError("redirect wait missing")
    return submitted, submitted and not refused


def _verify_outcome(events, remaining, arm, submitted, accepted, previous):
    """Fail a trial on an unmatched fault, missing order proof or unexplained side effect."""
    rpc = _rpc(events)
    receipt = _receipt(events)
    committed = arm != "before_write"
    units = 2 if committed else int(previous)
    get = "cartservice.GetCart"
    expected = [(get, "OK", int(previous))]
    if committed:
        expected.append(("cartservice.AddItem", "OK", None))
    if arm in _MARKER:
        expected.append((_MARKER[arm], "OK" if arm == "view_wait" else "Unavailable", None))
    if arm in ("view_wait", "normal"):
        expected.append((get, "OK", 1))
    if submitted:
        expected.append((get, "OK", int(units > 0)))
    if accepted:
        expected.extend(
            [
                ("paymentservice.Charge", "OK", None),
                ("cartservice.EmptyCart", "OK", None),
                ("emailservice.SendOrderConfirmation", "OK", None),
            ]
        )
    if rpc != expected:
        raise ValueError("inconsistent fixture sequence")
    item = "requested" if committed else "earlier" if previous else None
    if receipt != (
        {"item": item, "units": units, "shipping_cents": 200, "charge_cents": 200 + 517 * units}
        if accepted
        else None
    ):
        raise ValueError("unexpected charge or order contents")
    if remaining != (0 if accepted else units):
        raise ValueError("unexpected final basket")
    cart = [
        {"method": name.split(".")[1], "lines": lines}
        for name, _, lines in rpc
        if name.startswith("cartservice.")
    ]
    return receipt, cart


def _trial(root, python, origin, variant, arm, *, stop=False, previous=False, task="checkout"):
    if previous and arm != "before_write":
        raise ValueError("the older item is a negative control for failed writes")
    raw, front, events, remaining = _request(
        root, python, origin, task, ARMS[arm], stop=stop, previous=previous
    )
    client, server = _generator(raw), _http(front)
    total = _duration(raw["total_ms"])
    if max(r["ms"] for r in client) > total + 1:
        raise ValueError("client request longer than the task")
    submitted, accepted = _verify_actions(
        front, client, server, task, arm, stop, variant == "reject_empty", previous
    )
    receipt, cart = _verify_outcome(events, remaining, arm, submitted, accepted, previous)
    return {
        "case": arm,
        "policy": "stop_after_error" if stop else variant,
        "previous": previous,
        "task": task,
        "client": client,
        "frontend": server,
        "cart": cart,
        "total_ms": total,
        "submitted": submitted,
        "order": receipt,
        "remaining_units": remaining,
    }


def run(source, python, repeats):
    if not 1 <= repeats <= 10 or not python.is_file():
        raise ValueError("supply a local Locust interpreter and 1 to 10 repeats")
    runs = []
    for variant in ("as_is", "reject_empty"):
        with TemporaryDirectory(prefix="journey-") as tmp:
            root = Path(tmp) / "lab"
            upstream.copy_sources(root, source)
            _prepare(source, root)
            runtime.offline_build(root, journey=variant)
            cases = [
                (arm, {"stop": stop})
                for stop in ([False, True] if variant == "as_is" else [False])
                for arm in ARMS
            ]
            cases.append(("before_write", {"previous": True}))
            if variant == "as_is":
                cases.append(("before_write", {"previous": True, "stop": True}))
                cases.append(("view_failure", {"task": "addToCart"}))
            with runtime.services(root, root / "probe.control", root / "events.jsonl", amounts=True) as url:
                _trial(root, python, url, variant, "normal")
                for i in range(1, repeats + 1):
                    for arm, options in cases:
                        runs.append({"round": i, **_trial(root, python, url, variant, arm, **options)})
                    cases.reverse()
                _trial(root, python, url, variant, "normal")
    return {
        "schema": "checkout-journey-v2",
        "upstream": upstream.REVISION,
        "locustfile_sha256": journey_client.SCRIPT,
        "requirements_sha256": journey_client.LOCK,
        "repeats": repeats,
        "trials": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--client-python", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists() or not args.out.parent.is_dir():
        parser.error("choose a new file in an existing directory")
    data = run(args.source.absolute(), args.client_python.absolute(), args.repeats)
    _write(args.out, data)
    print(f"verified {len(data['trials'])} synthetic visits")


if __name__ == "__main__":
    main()
