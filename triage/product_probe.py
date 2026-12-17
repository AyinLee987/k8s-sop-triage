"""Check one pinned Online Boutique product page. No form submissions or RPC attribution."""

from __future__ import annotations

import http.client
import re
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser

from triage.business_probe import DEFAULT_PRODUCT, MAX_BYTES, STATUSES, _target

_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_SKU = re.compile(r"[A-Z0-9]{10}")
_ID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})")


def _require(test):
    if not test:
        raise ValueError("unrecognized product page")


@dataclass(eq=False)
class _Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    text: list = field(default_factory=list)

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()

    def has(self, name):
        return name in (self.attrs.get("class") or "").split()

    def find(self, tag, name=None):
        return [n for n in self.walk() if n.tag == tag and (not name or n.has(name))]

    def one(self, tag, name=None):
        (node,) = self.find(tag, name)
        return node

    def value(self):
        _require(not self.children)
        return " ".join("".join(self.text).split())


class _Document(HTMLParser):
    """Require a balanced template. Never execute scripts or load linked resources."""

    def __init__(self, text):
        super().__init__()
        self.root = _Node("root")
        self.stack = [self.root]
        self.remaining = 4096
        self.feed(text)
        self.close()
        _require(len(self.stack) == 1 and not self.root.text)

    def handle_starttag(self, tag, attrs):
        self.remaining -= 1
        _require(self.remaining >= 0 and len(self.stack) <= 48 and len(attrs) == len(dict(attrs)))
        node = _Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        _require(tag in _VOID)
        self.handle_starttag(tag, attrs)

    def handle_data(self, data):
        if data.strip():
            self.stack[-1].text.append(data)

    def handle_endtag(self, tag):
        _require(len(self.stack) > 1 and self.stack.pop().tag == tag)


def page_cards(text: str, session: str, product: str) -> tuple[str, tuple[str, ...]]:
    """Return private request and product identifiers only to the local caller."""
    doc = _Document(text).root
    (html,) = doc.children
    _require(html.tag == "html" and html.attrs == {"lang": "en"})
    body = html.one("body")
    head, direct_body = html.children
    _require(head.tag == "head" and direct_body is body and not body.attrs)
    _require(not html.find("base") and not html.find("style"))
    main, footer = body.one("main"), body.one("footer")
    _require(
        main in body.children
        and footer in body.children
        and body.children.index(main) < body.children.index(footer)
    )
    _require(main.attrs == {"role": "main"} and not main.text)
    for node in (html, body, *main.walk(), *footer.walk()):
        _require("hidden" not in node.attrs and "style" not in node.attrs and "aria-hidden" not in node.attrs)
        _require(node.tag not in ("script", "template", "style", "noscript", "iframe"))
    social = footer.one("div", "footer-social")
    _require(any("hosted for demo purposes only" in value for node in social.walk() for value in node.text))
    tokens = " ".join(s for node in footer.find("small") for s in node.text)
    _require(tokens.count("session-id:") == tokens.count("request-id:") == 1)
    (identity,) = [node for node in social.find("small") if any("request-id:" in v for v in node.text)]
    prefix = f"session-id: {session} — request-id: "
    value = identity.value()
    request = value.removeprefix(prefix)
    _require(value.startswith(prefix) and _ID.fullmatch(request))

    # A missing section is meaningful only inside the intact empty slot between
    # the actual product and ad. Ignore unrelated /product/ links in the ad.
    item, slot, ad = main.children
    _require(item.tag == ad.tag == slot.tag == "div" and item.has("h-product") and ad.has("ad"))
    _require(not slot.attrs and not slot.text)
    form = item.one("form")
    _require(form.attrs.get("method") == "POST" and form.attrs.get("action") == "/cart")
    (choice,) = [node for node in form.find("input") if node.attrs.get("name") == "product_id"]
    _require(choice.attrs.get("type") == "hidden" and choice.attrs.get("value") == product)
    _require(form.one("button").value() == "Add To Cart")
    _require(item.one("h2").value() and item.one("p", "product-price").value())
    sections = [n for n in body.walk() if n.has("recommendations")]
    if not slot.children:
        _require(not sections)
        return request, ()
    (section,) = slot.children
    _require(sections == [section])
    _element(section, "section", "recommendations")
    (container,) = section.children
    _element(container, "div", "container")
    (row,) = container.children
    _element(row, "div", "row")
    (column,) = row.children
    _element(column, "div", "col-xl-10 offset-xl-1")
    heading, recommendations = column.children
    _require(heading.tag == "h2" and not heading.attrs and heading.value() == "You May Also Like")
    _element(recommendations, "div", "row")
    _require(recommendations.children)
    # More than four is itself a count violation, provided every card is intact.
    return request, tuple(_card_id(card) for card in recommendations.children)


def _element(node, tag, classes=""):
    attrs = {"class": classes} if classes else {}
    _require(node.tag == tag and not node.text and node.attrs == attrs)


def _card_id(card):
    _element(card, "div", "col-md-3")
    (container,) = card.children
    _element(container, "div")
    link, caption = container.children
    _require(link.tag == "a" and not link.text and link.attrs.keys() == {"href"})
    href = link.attrs.get("href") or ""
    _require(href.startswith("/product/") and _SKU.fullmatch(href[9:]))
    (picture,) = link.children
    _require(picture.tag == "img" and picture.attrs.keys() == {"src", "alt"})
    _require((picture.attrs["src"] or "").startswith("/static/img/products/"))
    _element(caption, "div")
    (title,) = caption.children
    _require(title.tag == "h5" and not title.attrs and title.value())
    return href[9:]


@dataclass(frozen=True)
class ProductResult:
    status: str
    reason: str
    expected_cards: int
    visible_cards: int | None
    http_status: int | None
    duration_seconds: float

    def as_dict(self):
        return asdict(self)


def _expected(value):
    if type(value) is not int or not 0 <= value <= 4:
        raise ValueError("set the lab's expected recommendation count in 0..4")
    return value


def assess(cards: tuple[str, ...], product: str, expected: int) -> tuple[str, str]:
    _expected(expected)
    if product in cards:
        return "violation", "current_product"
    if len(cards) != len(set(cards)):
        return "violation", "duplicate_product"
    if len(cards) != expected:
        return "violation", "count_mismatch"
    return "ok", ""


def validate_settings(base_url: str, *, expected_cards: int, sandbox: bool, product_id: str, timeout: float):
    host, port = _target(base_url, sandbox)
    if not isinstance(product_id, str) or not _SKU.fullmatch(product_id):
        raise ValueError("expected a ten-character Online Boutique SKU")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("timeout must be positive and at most 30 seconds")
    expected = _expected(expected_cards)
    return host, port, expected


class _RejectedLength(http.client.HTTPException):
    """The parser read the status and headers but refused the length before returning a response."""

    def __init__(self, status):
        super().__init__("unusable product response length")
        self.status = status


class _ProductResponse(http.client.HTTPResponse):
    def begin(self):
        try:
            super().begin()
        except http.client.HTTPException:
            # Some runtimes reject conflicting lengths here. Never read the
            # body or choose one value. Preserve only the known status code.
            if self.headers is not None and type(self.status) is int:
                lengths = self.headers.get_all("Content-Length", [])
                if len(lengths) > 1 or any("," in value for value in lengths):
                    raise _RejectedLength(self.status) from None
            raise


def run_once(
    base_url: str,
    *,
    expected_cards: int,
    sandbox: bool = False,
    product_id: str = DEFAULT_PRODUCT,
    timeout: float = 5.0,
) -> ProductResult:
    """A single GET with a fresh synthetic session. Do not follow redirects or probe linked items."""
    host, port, expected = validate_settings(
        base_url, expected_cards=expected_cards, sandbox=sandbox, product_id=product_id, timeout=timeout
    )
    session = "b05e0001" + str(uuid.uuid4())[8:]
    started = time.perf_counter()
    code = None

    def result(status, reason, count=None):
        return ProductResult(status, reason, expected, count, code, round(time.perf_counter() - started, 6))

    headers = {
        "Cookie": f"shop_session-id={session}; shop_currency=USD",
        "User-Agent": "boutique-product-probe/1",
        "Connection": "close",
    }
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    conn.response_class = _ProductResponse
    try:
        conn.request("GET", "/product/" + product_id, headers=headers)
        response = conn.getresponse()
        code = response.status
        if code != 200:
            return result("failed", "unexpected_http")
        headers = response.headers
        lengths = headers.get_all("Content-Length", [])
        encodings = headers.get_all("Transfer-Encoding", [])
        if (
            len(headers.get_all("Content-Type", [])) != 1
            or headers.get_content_type() != "text/html"
            or headers.get_content_charset("utf-8") != "utf-8"
            or headers.get("Content-Encoding", "identity").lower() != "identity"
            or len(lengths) > 1
            or (lengths and (encodings or not re.fullmatch(r"[0-9]+", lengths[0])))
            or (encodings and (len(encodings) > 1 or not response.chunked))
        ):
            return result("unknown", "unrecognized_page")
        if response.length is not None and response.length > MAX_BYTES:
            return result("unknown", "oversized_page")
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES or response.length:
            return result("unknown", "invalid_size")
        _, cards = page_cards(body.decode("utf-8"), session, product_id)
        status, reason = assess(cards, product_id, expected)
        return result(status, reason, len(cards))
    except _RejectedLength as exc:
        code = exc.status
        return result("unknown", "unrecognized_page") if code == 200 else result("failed", "unexpected_http")
    except (OSError, http.client.HTTPException):
        return result("failed", "transport")
    except (ValueError, AssertionError, RecursionError):
        return result("unknown", "unrecognized_page")
    finally:
        conn.close()


class ProductMetrics:
    """One immutable snapshot per attempted observation. No item or session labels."""

    def __init__(self, expected_cards):
        self.expected = _expected(expected_cards)
        self._runs = Counter()
        self._last = None
        self._finished = 0

    def record(self, result: ProductResult):
        if result.status not in STATUSES or self.expected != result.expected_cards:
            raise ValueError("inconsistent product probe result")
        self._runs[result.status] += 1
        self._last = result
        self._finished = int(time.time())

    def render(self) -> bytes:
        prefix = "boutique_product_probe_"
        lines = []

        def measure(field, help_text, value):
            key = prefix + field
            lines.extend((f"# HELP {key} {help_text}", f"# TYPE {key} gauge", f"{key} {value}"))

        def states(field, help_text, kind, values):
            key = prefix + field
            lines.extend((f"# HELP {key} {help_text}", f"# TYPE {key} {kind}"))
            lines.extend(f'{key}{{status="{s}"}} {values[s]}' for s in STATUSES)

        measure("expected_cards", "Recommendations required on this sandbox product.", self.expected)
        measure(
            "last_finished_seconds", "Completion time in Unix seconds, zero before first run.", self._finished
        )
        states("runs_total", "Completed product checks by outcome.", "counter", self._runs)
        if self._last:
            states("last_status", "One for the most recent outcome.", "gauge", Counter([self._last.status]))
            if self._last.visible_cards is not None:
                measure(
                    "last_visible_cards",
                    "Recommendation cards in the last recognized page.",
                    self._last.visible_cards,
                )
        return ("\n".join(lines) + "\n").encode("ascii")
