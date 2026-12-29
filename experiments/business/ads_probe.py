"""R184. Simultaneous, same-route observations from two isolated storefronts."""

from __future__ import annotations

import inspect
import re

from experiments.business import slow_probe
from triage.holmes_io import parse_object

IMAGE = slow_probe.IMAGE
PRODUCT = "/product/OLJCESPC7Z"
PERIOD_NS = 1_000_000_000
STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+")


def _session(token, seq, side):
    """Each run, ordinal and endpoint has its own synthetic cookie."""
    return f"{token[:8]}-{token[8:]}-4000-800{side.lower()}-{seq:012x}"


def _worker(token, count, period_ns, product):
    """Standalone standard-library code for the cached loadgenerator image."""
    import html
    import http.client
    import json
    import re
    import threading
    import time

    def content(body, path):
        if path == "/":
            main = b"hot-product-card" in body and b'href="/product/OLJCESPC7Z"' in body
        else:
            main = b'class="h-product container"' in body and bool(
                re.search(
                    rb'<input\s+type="hidden"\s+name="product_id"\s+value="OLJCESPC7Z"',
                    body,
                )
            )
        link = re.search(
            rb'<strong>\s*Ad\s*</strong>\s*<a\s+href="([^"]+)"[^>]*>([^<]+)</a>', body
        )
        ad = bool(
            link
            and link[1].strip()
            and html.unescape(link[2].decode("utf8", "replace")).strip()
        )
        return main, ad

    output = threading.Lock()

    def fetch(seq, side, due):
        session = _session(token, seq, side)
        path = "/" if seq % 2 else product
        headers = {"Cookie": f"shop_session-id={session}; shop_currency=USD"}
        conn = http.client.HTTPConnection("frontend-" + side.lower(), 80, timeout=5)
        start = time.monotonic_ns()
        try:
            conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            body = response.read()
            status = response.status
        except (OSError, http.client.HTTPException):
            status, body = 0, b""
        elapsed = time.monotonic_ns() - start
        conn.close()
        main, ad = content(body, path)
        row = {
            "seq": seq,
            "side": side,
            "session": session,
            "late_ns": start - due,
            "elapsed_ns": elapsed,
            "status": status,
            "main": main,
            "ad": ad,
        }
        with output:
            print(json.dumps(row, separators=(",", ":")), flush=True)

    workers = []
    origin = time.monotonic_ns()
    for i in range(count):
        due = origin + i * period_ns
        while (remaining := due - time.monotonic_ns()) > 0:
            time.sleep(remaining / 1_000_000_000)
        # Balance the launch order within each route, without waiting for HTTP.
        for side in "AB" if (i // 2) % 2 == 0 else "BA":
            worker = threading.Thread(target=fetch, args=(i + 1, side, due))
            worker.start()
            workers.append(worker)
    for worker in workers:
        worker.join()


def _require(ok):
    if not ok:
        raise ValueError("invalid paired storefront observation")


def _validate(token, count):
    _require(type(token) is str and re.fullmatch("[a-f0-9]{12}", token))
    _require(type(count) is int and 1 <= count <= 3600)


def pod(ns, name, token, count):
    _validate(token, count)
    _require(
        type(name) is str
        and len(name) <= 63
        and re.fullmatch(r"ads-[a-z0-9-]*[a-z0-9]", name)
    )
    data = slow_probe.pod(ns, 1, IMAGE)
    data["metadata"]["name"] = name
    data["metadata"]["labels"]["app"] = name
    spec = data["spec"]
    spec["activeDeadlineSeconds"] = count + 90
    (container,) = spec["containers"]
    container["name"] = name
    script = inspect.getsource(_session) + "\n" + inspect.getsource(_worker)
    container["command"][-1] = (
        script + f"\n_worker({token!r}, {count}, {PERIOD_NS}, {PRODUCT!r})\n"
    )
    return data


def _decode(line):
    try:
        return parse_object(line)
    except (ValueError, RecursionError):
        raise ValueError("invalid storefront log format") from None


def parse(log, token, count):
    """Parse a possibly incomplete set of fully emitted JSON lines."""
    _validate(token, count)
    _require(type(log) is str)
    rows = {}
    for line in log.splitlines():
        if not line.strip():
            continue
        row = _decode(STAMP.sub("", line.strip()))
        _require(
            row.keys()
            == {
                "seq",
                "side",
                "session",
                "late_ns",
                "elapsed_ns",
                "status",
                "main",
                "ad",
            }
        )
        seq, side, status = row["seq"], row["side"], row["status"]
        _require(type(seq) is int and 1 <= seq <= count and side in ("A", "B"))
        _require(
            row["session"] == _session(token, seq, side) and (seq, side) not in rows
        )
        _require(
            type(row["late_ns"]) is int
            and 0 <= row["late_ns"] < (count + 90) * PERIOD_NS
        )
        _require(
            type(row["elapsed_ns"]) is int
            and 0 < row["elapsed_ns"] < (count + 90) * PERIOD_NS
        )
        _require(type(status) is int and (status == 0 or 100 <= status <= 599))
        _require(type(row["main"]) is type(row["ad"]) is bool)
        _require(status or not (row["main"] or row["ad"]))
        rows[seq, side] = row
    return rows


def join(log, front, token, count):
    """Verify requests across both complete frontend logs before stripping identifiers."""
    rows = parse(log, token, count)
    _require(
        len(rows) == 2 * count and type(front) is dict and front.keys() == {"A", "B"}
    )
    sessions = {row["session"]: key for key, row in rows.items()}
    active = {}
    ids = {}
    seen = set()
    done = {}
    warnings = set()
    for side, text in front.items():
        _require(type(text) is str)
        for line in text.splitlines():
            line = STAMP.sub("", line.strip())
            if not line.startswith("{"):
                continue
            item = _decode(line)
            sid = item.get("session")
            req = item.get("http.req.id")
            _require(sid is None or type(sid) is str)
            _require(req is None or type(req) is str)
            if sid not in sessions:
                _require(req not in ids)
                if req:
                    seen.add(req)
                continue
            key = sessions[sid]
            seq, target = key
            _require(side == target and req and req.strip() and req not in seen)
            _require(ids.setdefault(req, sid) == sid)
            path = "/" if seq % 2 else PRODUCT
            _require(
                item.get("http.req.method") == "GET"
                and item.get("http.req.path") == path
            )
            event = item.get("message")
            if event == "request started":
                _require(key not in active and key not in done)
                active[key] = req
                continue
            _require(active.get(key) == req)
            if event == "failed to retrieve ads":
                _require(key not in warnings)
                warnings.add(key)
            if event == "request complete":
                status, ms = item.get("http.resp.status"), item.get("http.resp.took_ms")
                _require(type(status) is int and status == rows[key]["status"])
                _require(type(ms) is int and 0 <= ms < 2**53)
                active.pop(key)
                row = rows[key]
                done[key] = [
                    row["late_ns"],
                    row["elapsed_ns"],
                    status,
                    row["main"],
                    row["ad"],
                    ms,
                    key in warnings,
                ]
    _require(not active and done.keys() == rows.keys())
    return [[done[i, "A"], done[i, "B"]] for i in range(1, count + 1)]
