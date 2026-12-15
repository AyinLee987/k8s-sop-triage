"""A bounded, synthetic Online Boutique v0.10.3 checkout in an explicitly selected lab.

A successful HTTP status alone proves nothing about the cart. Unknown HTML, a
lost session, and a failed request must never turn into a successful observation.
"""
from __future__ import annotations

import http.client
import math
import re
import threading
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import date
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlencode

DEFAULT_PRODUCT = "OLJCESPC7Z"
CHECKS = ("cart_contents", "display_total", "cart_cleared")
STATUSES = ("ok", "violation", "failed", "unknown")
MAX_BYTES = 512 * 1024


@dataclass(frozen=True)
class ProbeResult:
    status: str
    stage: str
    checks: dict[str, str]
    reason: str
    http_status: int | None
    duration_seconds: float
    cart_cents: int | None = None
    receipt_cents: int | None = None

    @property
    def checkout_unconfirmed(self) -> bool:
        """No reliable confirmation after attempting checkout. This does not imply a charge."""
        if self.stage != "checkout" or self.status not in ("failed", "unknown"):
            return False
        # v0.10.3 placeOrderHandler rejects an invalid form with 422 before
        # PlaceOrder. Other HTTP errors can occur after a payment, as can a
        # lost connection or an incomplete confirmation page (including 200).
        return self.reason in ("transport", "unrecognized_page") or (
            self.reason == "unexpected_http" and self.http_status != 422
        )

    def as_dict(self) -> dict:
        # Only surface the warning when needed. Never export the request or amounts.
        public = {k: v for k, v in asdict(self).items() if k not in ("cart_cents", "receipt_cents")}
        if self.checkout_unconfirmed:
            public.update(checkout_unconfirmed=True, advice="结账结果未确认，请先核对订单和支付记录，切勿重发。")
        return public


def _target(base_url: str, sandbox: bool) -> tuple[str, int]:
    # No arbitrary origins, userinfo, paths, public hosts or proxy configuration.
    if sandbox is not True:
        raise ValueError("explicit --sandbox opt-in is required for a sandbox probe")
    if base_url in ("http://frontend.boutique.svc.cluster.local", "http://frontend.boutique.svc.cluster.local:80"):
        return "frontend.boutique.svc.cluster.local", 80
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", base_url)
    if match and 1 <= int(match[1]) <= 65535:
        return "127.0.0.1", int(match[1])
    raise ValueError("use http://127.0.0.1:PORT or http://frontend.boutique.svc.cluster.local")


class _Page(HTMLParser):
    """Read complete, scoped template sections only. Ignore recommendation cards."""

    CLASSES = frozenset({
        "empty-cart-section", "cart-summary-item-row", "cart-summary-total-row", "order-complete-section"
    })

    def __init__(self, html: str):
        super().__init__()
        self.blocks = {name: [] for name in self.CLASSES}
        self._tags: list[str] = []
        self._text: list[str] = []
        self._capture = ""
        self.feed(html)
        self.close()
        if self._tags:
            raise ValueError("incomplete page")

    def handle_starttag(self, tag, attrs):
        if tag not in ("section", "div"):
            return
        selected = self.CLASSES.intersection((dict(attrs).get("class") or "").split())
        if selected:
            if self._tags or len(selected) != 1:
                raise ValueError("ambiguous page")
            self._capture = next(iter(selected))
            self._text = []
        if self._capture:
            self._tags.append(tag)

    def handle_data(self, data):
        if self._capture and self.lasttag not in ("script", "style"):
            self._text.append(data)

    def handle_endtag(self, tag):
        if not self._tags or tag not in ("section", "div"):
            return
        if tag != self._tags.pop():
            raise ValueError("malformed page")
        if not self._tags:
            self.blocks[self._capture].append(" ".join(" ".join(self._text).split()))
            self._capture = ""

    def cart(self) -> list[tuple[str, int]]:
        empty = self.blocks["empty-cart-section"]
        rows = self.blocks["cart-summary-item-row"]
        if empty:
            if rows or len(empty) != 1 or "Your shopping cart is empty!" not in empty[0]:
                raise ValueError("ambiguous cart")
            return []
        items = []
        for row in rows:
            skus = re.findall(r"\bSKU\s*#([A-Z0-9]{10})\b", row)
            quantities = re.findall(r"\bQuantity:\s*(\d{1,6})\b", row)
            if len(skus) != 1 or len(quantities) != 1:
                raise ValueError("unknown item")
            items.append((skus[0], int(quantities[0])))
        if not items:
            raise ValueError("unknown cart")
        return items

    def total(self, *, order=False) -> str | None:
        blocks = self.blocks["order-complete-section" if order else "cart-summary-total-row"]
        if len(blocks) != 1 or (order and "Your order is complete!" not in blocks[0]):
            raise ValueError("missing confirmation")
        # Compare canonical strings. USD is pinned by the probe cookie. The
        # receipt is reconstructed from order lines, not a payment ledger.
        label = "Total Paid" if order else "Total"
        amounts = re.findall(rf"\b{label}\s*(\$[0-9]+\.[0-9]{{2}})(?=\s|$)", blocks[0])
        return amounts[0] if len(amounts) == 1 else None


def _checkout_form() -> dict:
    # The public demo uses a simulated paymentservice. Never accept user-supplied card data.
    return {
        "email": "probe@example.invalid", "street_address": "1 Test Street", "zip_code": "94043",
        "city": "Mountain View", "state": "CA", "country": "United States",
        "credit_card_number": "4242" * 4, "credit_card_expiration_month": "12",
        "credit_card_expiration_year": str(date.today().year + 1), "credit_card_cvv": "123",
    }


class _RequestFailure(Exception):
    pass


def run_once(
    base_url: str, *, sandbox: bool = False, product_id: str = DEFAULT_PRODUCT, quantity: int = 2,
    timeout: float = 5.0,
) -> ProbeResult:
    """Make one new-session purchase against the demo. Never retry a mutation."""
    host, port = _target(base_url, sandbox)
    if not re.fullmatch("[A-Z0-9]{10}", product_id):
        raise ValueError("expected a ten-character Online Boutique SKU")
    if type(quantity) is not int or not 1 <= quantity <= 10:
        raise ValueError("quantity must be an integer in 1..10")
    if not math.isfinite(timeout) or not 0 < timeout <= 30:
        raise ValueError("timeout must be positive and at most 30 seconds")

    # GetTickCount64 on Windows Python 3.12 can report 0 for a complete checkout.
    started = time.perf_counter()
    session = "b05e0001" + str(uuid.uuid4())[8:]
    checks = dict.fromkeys(CHECKS, "unknown")
    stage = "initial_cart"
    code = None
    cart_cents = receipt_cents = None

    def cents(label: str | None) -> int | None:
        # total() already enforced a dollar sign, decimal point and exactly two digits.
        return int(label[1:].replace(".", "")) if label else None

    def result(status: str, reason: str = "") -> ProbeResult:
        # A later missing observation must not erase a proven violation.
        if "fail" in checks.values():
            status = "violation"
        return ProbeResult(status, stage, checks.copy(), reason, code, round(time.perf_counter() - started, 6),
                           cart_cents, receipt_cents)

    def request(path: str, form: dict | None = None) -> str:
        nonlocal code
        code = None
        headers = {"Cookie": f"shop_session-id={session}; shop_currency=USD",
                   "User-Agent": "boutique-business-probe/1", "Connection": "close"}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        try:
            conn.request("GET" if form is None else "POST", path, urlencode(form) if form else None, headers)
            response = conn.getresponse()
            code = response.status
            if stage == "add":
                if code != 302 or response.getheader("Location") != "/cart":
                    raise _RequestFailure
                return ""
            if code != 200:
                raise _RequestFailure
            if response.length is not None and response.length > MAX_BYTES:
                raise ValueError("oversized page")
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES or response.length:
                raise ValueError("oversized or incomplete page")
            html = body.decode("utf-8")
            # v0.10.3 prints this in the footer. A missing footer or changed
            # session can make a freshly empty post-checkout cart misleading.
            if re.findall(r"\bsession-id:\s*([0-9a-f-]+)", html) != [session]:
                raise ValueError("session changed")
            if stage == "initial_cart" and "hosted for demo purposes only" not in html:
                raise ValueError("missing demo footer")
            return html
        finally:
            conn.close()

    try:
        if _Page(request("/cart")).cart():
            return result("unknown", "nonempty_initial_cart")
        stage = "add"
        request("/cart", {"product_id": product_id, "quantity": quantity})
        stage = "verify_items"
        cart = _Page(request("/cart"))
        if cart.cart() != [(product_id, quantity)]:
            checks["cart_contents"] = "fail"
            return result("violation", "cart_mismatch")
        checks["cart_contents"] = "pass"
        expected = cart.total()
        cart_cents = cents(expected)
        stage = "checkout"
        paid = _Page(request("/cart/checkout", _checkout_form())).total(order=True)
        receipt_cents = cents(paid)
        if expected is not None and paid is not None:
            checks["display_total"] = "pass" if expected == paid else "fail"
        stage = "verify_empty"
        checks["cart_cleared"] = "fail" if _Page(request("/cart")).cart() else "pass"
        stage = "done"
        if "unknown" in checks.values():
            return result("unknown", "unreadable_total")
        return result("ok")
    except _RequestFailure:
        return result("failed", "unexpected_http")
    except (OSError, http.client.HTTPException):
        return result("failed", "transport")
    except (ValueError, AssertionError):  # HTMLParser raises AssertionError for some malformed declarations.
        return result("unknown", "unrecognized_page")


class ProbeMetrics:
    """Fixed label sets. A single writer publishes a complete text snapshot after each run."""

    def __init__(self):
        self._counts = Counter()
        self._failures = Counter()
        self._last: ProbeResult | None = None
        self._timestamp = 0
        self._unconfirmed_count = 0
        self._last_unconfirmed_at = 0

    def record(self, result: ProbeResult):
        self._last = result
        self._timestamp = int(time.time())
        self._counts[result.status] += 1
        if result.checkout_unconfirmed:
            self._unconfirmed_count += 1
            self._last_unconfirmed_at = self._timestamp
        for check, state in result.checks.items():
            if state == "fail":
                self._failures[check] += 1

    def render(self) -> bytes:
        lines = [
            "# HELP boutique_probe_runs_total Completed probe runs by outcome.",
            "# TYPE boutique_probe_runs_total counter",
        ]
        for status in STATUSES:
            lines.append(f'boutique_probe_runs_total{{status="{status}"}} {self._counts[status]}')
        lines.append("# HELP boutique_probe_violations_total Confirmed probe violations by check.")
        lines.append("# TYPE boutique_probe_violations_total counter")
        for check in CHECKS:
            lines.append(f'boutique_probe_violations_total{{check="{check}"}} {self._failures[check]}')
        lines.append("# HELP boutique_probe_last_finished_seconds Unix completion time, or zero before the first run.")
        lines.extend(["# TYPE boutique_probe_last_finished_seconds gauge",
                      f"boutique_probe_last_finished_seconds {self._timestamp}"])
        # A later successful run uses a new session. It cannot resolve an
        # earlier uncertain order. This history starts fresh on process restart.
        lines.extend([
            "# HELP boutique_probe_checkout_unconfirmed_total Checkout attempts without reliable confirmation.",
            "# TYPE boutique_probe_checkout_unconfirmed_total counter",
            f"boutique_probe_checkout_unconfirmed_total {self._unconfirmed_count}",
            "# HELP boutique_probe_last_checkout_unconfirmed_seconds Last such attempt's completion time or zero.",
            "# TYPE boutique_probe_last_checkout_unconfirmed_seconds gauge",
            f"boutique_probe_last_checkout_unconfirmed_seconds {self._last_unconfirmed_at}",
        ])
        if self._last:
            lines.extend([
                "# HELP boutique_probe_last_checkout_unconfirmed One if the last probe lacked checkout confirmation.",
                "# TYPE boutique_probe_last_checkout_unconfirmed gauge",
                f"boutique_probe_last_checkout_unconfirmed {int(self._last.checkout_unconfirmed)}",
            ])
            lines.append("# HELP boutique_probe_last_duration_seconds Duration of the last completed probe run.")
            lines.extend(["# TYPE boutique_probe_last_duration_seconds gauge",
                          f"boutique_probe_last_duration_seconds {self._last.duration_seconds}",
                          "# HELP boutique_probe_last_status One for the last run outcome, zero for the others.",
                          "# TYPE boutique_probe_last_status gauge"])
            for status in STATUSES:
                lines.append(f'boutique_probe_last_status{{status="{status}"}} {int(self._last.status == status)}')
            lines.append("# HELP boutique_probe_last_check One for the observed state of each check on the last run.")
            lines.append("# TYPE boutique_probe_last_check gauge")
            for check in CHECKS:
                for state in ("pass", "fail", "unknown"):
                    value = int(self._last.checks[check] == state)
                    lines.append(f'boutique_probe_last_check{{check="{check}",state="{state}"}} {value}')
        return ("\n".join(lines) + "\n").encode("ascii")


def metrics_server(address: tuple[str, int], metrics) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *_):
            pass  # Never log paths, request bodies or headers.

        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return
            body = self.server.snapshot
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(address, Handler)
    server.snapshot = metrics.render()
    return server


def serve_metrics(address: tuple[str, int], interval: int, metrics, attempt) -> int:
    with metrics_server(address, metrics) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            while True:
                start = time.monotonic()
                metrics.record(attempt())
                server.snapshot = metrics.render()  # A scrape reads a single immutable snapshot.
                time.sleep(max(0, interval - (time.monotonic() - start)))
        except KeyboardInterrupt:
            return 0
        finally:
            server.shutdown()
