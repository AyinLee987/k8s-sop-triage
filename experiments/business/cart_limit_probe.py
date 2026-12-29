"""R174. Time an isolated add and its same-session cart page in Online Boutique."""

from __future__ import annotations

import inspect
import json
import re

from experiments.business import slow_probe

COUNT = 32
PERIOD_NS = 3_737_000_000


def _worker(count, period_ns):
    """Self-contained client for the cached Python image. Never log response contents."""
    import http.client
    import json
    import re
    import threading
    import time
    import uuid

    def utc():
        seconds, nanos = divmod(time.time_ns(), 1_000_000_000)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds))
        return f"{stamp}.{nanos // 1000:06d}Z"

    def page(body, session):
        # Check the pinned v0.10.3 templates separately. A product in the
        # recommendations must not be counted as an item in the cart.
        if re.findall(rb"\bsession-id:\s*([0-9a-f-]+)", body) != [session.encode()]:
            return False, False, "session"
        cart, _, tail = body.partition(b'<section class="recommendations">')
        cards, closed, _ = tail.partition(b"</section>")
        recommendations = bool(
            closed and re.search(rb'<a href="/product/[A-Z0-9]+">', cards)
        )
        before, marker, line = cart.partition(
            b'<div class="row cart-summary-item-row">'
        )
        line = line.partition(b"</section>")[0]
        item = (
            b"<h3>Cart (1)</h3>" in before
            and bool(marker)
            and cart.count(marker) == 1
            and re.findall(rb"SKU #([A-Z0-9]+)\s*<", line) == [b"OLJCESPC7Z"]
            and re.findall(rb"Quantity:\s*(\d+)\s*<", line) == [b"1"]
        )
        return item, recommendations, None

    output = threading.Lock()

    def fetch(seq, due):
        session = str(uuid.uuid4())
        cookie = {"Cookie": f"shop_session-id={session}; shop_currency=USD"}
        headers = {**cookie, "Content-Type": "application/x-www-form-urlencoded"}
        conn = http.client.HTTPConnection("frontend", 80, timeout=10)
        post = get = split = error = None
        item = recommendations = False
        start_utc = utc()
        start = time.monotonic_ns()
        try:
            conn.request("POST", "/cart", "product_id=OLJCESPC7Z&quantity=1", headers)
            response = conn.getresponse()
            post = response.status
            response.read()
            if post != 302:
                error = "post"
            elif response.getheader("Location") != "/cart":
                error = "redirect"
            else:
                split = time.monotonic_ns()
                conn.request("GET", "/cart", headers=cookie)
                response = conn.getresponse()
                get = response.status
                body = response.read()
                if get != 200:
                    error = "get"
        except TimeoutError:
            error = "timeout"
        except (OSError, http.client.HTTPException, ValueError):
            error = "request"
        end = time.monotonic_ns()
        end_utc = utc()
        conn.close()
        if error is None:
            item, recommendations, error = page(body, session)
        if split is None:
            split = end
        row = {
            "seq": seq,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "late_ns": start - due,
            "post_ns": split - start,
            "get_ns": end - split,
            "elapsed_ns": end - start,
            "post": post,
            "get": get,
            "item": item,
            "recommendations": recommendations,
            "error": error,
        }
        with output:
            print(json.dumps(row, separators=(",", ":")), flush=True)

    origin = time.monotonic_ns()
    workers = []
    for i in range(count):
        due = origin + i * period_ns
        while (remaining := due - time.monotonic_ns()) > 0:
            time.sleep(remaining / 1_000_000_000)
        worker = threading.Thread(target=fetch, args=(i + 1, due))
        worker.start()
        workers.append(worker)
    for worker in workers:
        worker.join()


def pod(ns, stage, image):
    """Reuse the restricted R139 Pod and change only its inline program."""
    manifest = slow_probe.pod(ns, stage, image)
    (container,) = manifest["spec"]["containers"]
    container["command"][-1] = (
        inspect.getsource(_worker) + f"\n_worker({COUNT}, {PERIOD_NS})\n"
    )
    return manifest


def _status(value):
    return value is None or (type(value) is int and 100 <= value <= 599)


def _outcome(row):
    post, get, error = row["post"], row["get"], row["error"]
    if not (_status(post) and _status(get)):
        return False
    if error is None:
        return post == 302 and get == 200
    if row["item"] or row["recommendations"]:
        return False
    if error == "session":
        return post == 302 and get == 200
    if error == "get":
        return post == 302 and get not in (None, 200)
    if error == "post":
        return post not in (None, 302) and get is None and not row["get_ns"]
    if error == "redirect":
        return post == 302 and get is None and not row["get_ns"]
    return error in ("timeout", "request") and (
        post == 302 or (get is None and not row["get_ns"])
    )


def _row(line, *, allow_reversal=False):
    line = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", line)
    try:
        row = json.loads(line)
    except ValueError:
        raise ValueError("invalid cart log") from None
    times = {"late_ns", "post_ns", "get_ns", "elapsed_ns"}
    fields = times | {
        "seq",
        "start_utc",
        "end_utc",
        "post",
        "get",
        "item",
        "recommendations",
        "error",
    }
    if not (
        isinstance(row, dict)
        and row.keys() == fields
        and type(row["seq"]) is int
        and 1 <= row["seq"] <= COUNT
        and slow_probe._utc(row["start_utc"])
        and slow_probe._utc(row["end_utc"])
        and (allow_reversal or row["start_utc"] <= row["end_utc"])
        and all(
            type(row[key]) is int and 0 <= row[key] <= 150_000_000_000 for key in times
        )
        and row["post_ns"] + row["get_ns"] == row["elapsed_ns"]
        and type(row["item"]) is type(row["recommendations"]) is bool
        and _outcome(row)
    ):
        raise ValueError("invalid cart reading")
    return row


def _rows(raw, *, allow_reversal=False):
    rows = [
        _row(line.strip(), allow_reversal=allow_reversal)
        for line in raw.splitlines()
        if line.strip()
    ]
    rows.sort(key=lambda r: r["seq"])
    if [r["seq"] for r in rows] != list(range(1, COUNT + 1)):
        raise ValueError("incomplete or duplicate cart observations")
    return rows


def parse(raw):
    """Require all 32 scheduled observations, preserving failures and late starts."""
    rows = _rows(raw)
    return {
        "start_utc": min(row.pop("start_utc") for row in rows),
        "end_utc": max(row.pop("end_utc") for row in rows),
        "rows": rows,
    }


def parse_monotonic(raw):
    """Measure the action span on the worker's clock, flagging any UTC reversals."""
    rows = _rows(raw, allow_reversal=True)
    starts = [(row["seq"] - 1) * PERIOD_NS + row["late_ns"] for row in rows]
    last = max(
        start + row["elapsed_ns"] for start, row in zip(starts, rows, strict=True)
    )
    reversals = sum(row.pop("start_utc") > row.pop("end_utc") for row in rows)
    return {
        "rows": rows,
        "duration_ns": last - min(starts),
        "wall_reversals": reversals,
    }
