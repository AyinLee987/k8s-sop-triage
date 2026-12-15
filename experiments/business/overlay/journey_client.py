"""Single-use Locust worker for the disposable, loopback-only journey experiment."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

SCRIPT = "476beb8b4e8ab5fe46d511515cd915b27ef3c7e1d818d482c2301ac2813dd9f3"
LOCK = "b444519b7d6792f9e15d7efe81a6c158e400a21df1432fa327b20aa10e07d1a5"


def _versions(lock):
    from importlib.metadata import version

    if hashlib.sha256(lock).hexdigest() != LOCK:
        raise ValueError("invalid dependency file")
    pins = re.findall(r"(?m)^([a-zA-Z0-9.-]+)==([a-zA-Z0-9.]+)$", lock.decode("ascii"))
    if len(pins) != 29:
        raise ValueError("incomplete dependency file")
    for package, number in pins:
        if version(package) != number:
            raise ValueError("pinned wheel mismatch")


def _loopback(port):
    def check(event, args):
        if event == "socket.connect":
            allowed = args[1] == ("127.0.0.1", port)
        elif event == "socket.getaddrinfo":
            allowed = args[:2] in (("127.0.0.1", port), ("127.0.0.1", str(port)))
        else:
            return
        if not allowed:
            raise ValueError("only the disposable frontend is available")

    sys.addaudithook(check)


def guarded(source):
    """Change only the decision after addToCart in this in-memory trial."""
    add = b'    l.client.post("/cart", {'
    call = b"    addToCart(l)\n"
    if source.count(add) != 1 or source.count(call) != 1:
        raise ValueError("unexpected task layout")
    return source.replace(add, b'    return l.client.post("/cart", {').replace(
        call,
        b"    result = addToCart(l)\n    if result is None or result.status_code != 200:\n        return\n",
    )


def _instrument(client, events, *, capture_headers=True):
    """One trace per synthetic task and one parent per top-level request."""
    import secrets

    send = client.request
    receipts = [] if capture_headers else None

    def observe(req):
        # geventhttpclient 2.3.3 follows 302 internally. The top-level
        # Locust event alone has access only to the terminal response.
        response = fetch(req)
        values = response.headers.getlist("x-boutique-lab-request")
        if (
            len(values) != 1
            or type(values[0]) is not str
            or not re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", values[0]
            )
        ):
            raise ValueError("missing or ambiguous lab response key")
        receipts[-1].append(hashlib.sha256(b"journey-response-v1" + values[0].encode("ascii")).hexdigest())
        return response

    trace = secrets.token_bytes(16)
    used = set()
    if not any(trace):
        raise ValueError("zero task identifier")

    def request(method, url, **kwargs):
        parent = secrets.token_bytes(8)
        if not any(parent) or parent in used or "headers" in kwargs:
            raise ValueError("invalid parent or unexpected request headers")
        used.add(parent)
        before = len(events)
        if capture_headers:
            receipts.append([])
        header = f"00-{trace.hex()}-{parent.hex()}-01"
        result = send(method, url, headers={"traceparent": header}, **kwargs)
        route = "/product" if url == "/product/0PUK6V6EV0" else url
        if len(events) != before + 1 or (events[-1]["method"], events[-1]["route"]) != (method, route):
            raise ValueError("missing or mismatched Locust event")
        # The other side performs the same projection inside the disposable OTLP sink.
        key = b"journey-v1" + trace
        events[-1].update(
            trace_id=hashlib.sha256(key).hexdigest(),
            parent_span_id=hashlib.sha256(key + parent).hexdigest(),
        )
        return result

    if capture_headers:
        fetch = client.client._urlopen
        client.client._urlopen = observe
    client.request = request
    return receipts


def run(options):
    port = options["port"]
    if type(port) is not int or not 1024 <= port <= 65535:
        raise ValueError("expected a temporary loopback port")
    task = options["task"]
    session = options["session"]
    if task not in ("checkout", "addToCart", "viewCart") or not re.fullmatch(
        r"b05e0001-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", session
    ):
        raise ValueError("expected a synthetic visit")
    source = Path("locustfile.py").read_bytes()
    if hashlib.sha256(source).hexdigest() != SCRIPT:
        raise ValueError("invalid task source")
    _versions(Path("requirements.txt").read_bytes())
    _loopback(port)
    # Import only inside this isolated process. Locust patches the standard library.
    import random
    import time
    from http.cookiejar import Cookie

    import locust
    from locust.env import Environment

    if locust.__version__ != "2.33.2":
        raise ValueError("wrong Locust runtime")
    if options.get("stop_after_error"):
        source = guarded(source)
    module = {"__name__": "journey_fixture"}
    exec(compile(source, "locustfile.py", "exec"), module)  # noqa: S102 - exact SHA-256 verified above
    events = []
    unexpected = []
    env = Environment()

    def report(request_type, name, response, exception, response_time, **_):
        route = "/product" if name == "/product/0PUK6V6EV0" else name
        if (request_type, route) not in (
            ("GET", "/product"),
            ("POST", "/cart"),
            ("POST", "/cart/checkout"),
            ("GET", "/cart"),
        ):
            unexpected.append(True)
            return
        events.append(
            {
                "method": request_type,
                "route": route,
                "status": response.status_code,
                "error": exception is not None,
                "ms": round(response_time, 3),
            }
        )

    env.events.request.add_listener(report)
    user_type = module["WebsiteUser"]
    user_type.host = f"http://127.0.0.1:{port}"
    user = user_type(env)
    receipts = (
        _instrument(user.client, events, capture_headers=options.get("capture_headers", True))
        if options.get("trace")
        else None
    )
    user.client.cookiejar.set_cookie(
        Cookie(
            0,
            "shop_session-id",
            session,
            None,
            False,
            "127.0.0.1",
            False,
            False,
            "/",
            True,
            False,
            None,
            True,
            None,
            None,
            {},
        )
    )
    behavior = module["UserBehavior"](user)
    module["fake"].seed_instance(2)
    random.seed(2)
    start = time.perf_counter_ns()
    module[task](behavior)
    elapsed = time.perf_counter_ns() - start
    if unexpected:
        raise ValueError("unexpected client request")
    result = {"requests": events, "total_ms": round(elapsed / 10**6, 3)}
    if receipts is not None:
        result["receipts"] = receipts
    return result


if __name__ == "__main__":
    if not sys.flags.isolated:
        raise SystemExit("use the isolated lab runner")
    print(json.dumps(run(json.load(sys.stdin)), allow_nan=False))
