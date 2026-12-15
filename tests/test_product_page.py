"""Synthetic product HTML only. No browser, backend, or template checkout required."""

from html import escape

import pytest

from triage.product_probe import DEFAULT_PRODUCT, assess, page_cards

SESSION = "b05e0001-1111-4111-8111-111111111111"
REQUEST = "22222222-2222-4222-8222-222222222222"
PRODUCTS = ("TEST000001", "TEST000002", "TEST000003", "TEST000004")
PICTURE = "/static/img/products/test.jpg"


def _card(product):
    return f"""<div class="col-md-3"><div>
    <a href="/product/{escape(product)}"><img alt="" src="{PICTURE}"></a>
    <div><h5>Sample &amp; Co.</h5></div>
    </div></div>"""


def page(session, products, *, request=REQUEST) -> str:
    """Render the fixed product and only the supplied recommendation IDs, in order."""
    cards = "".join(_card(product) for product in products)
    section = ""
    if cards:
        section = f"""<section class="recommendations">
        <div class="container"><div class="row"><div class="col-xl-10 offset-xl-1">
        <h2>You May Also Like</h2><div class="row">{cards}</div>
        </div></div></div></section>"""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><title>Online Boutique</title></head>
<body>
<header><a href="/assistant"><img alt="Assistant" style="width: 22px;" src="/static/icons/wand.svg" /></a></header>
<main role="main">
  <div class="h-product container">
    <div class="row">
      <div class="col-md-6"><img alt="" class="product-image" src="{PICTURE}" /></div>
      <div class="product-info col-md-5"><div class="product-wrapper">
        <h2>Sample item</h2><p class="product-price">$10.00</p>
        <form method="POST" action="/cart">
          <input type="hidden" name="product_id" value="{DEFAULT_PRODUCT}" />
          <select name="quantity" id="quantity"><option>1</option></select>
          <button type="submit" class="cymbal-button-primary">Add To Cart</button>
        </form>
      </div></div>
    </div>
  </div>
  <div>{section}</div>
  <div class="ad"><a href="/product/{DEFAULT_PRODUCT}" rel="nofollow noopener noreferrer">Ad</a></div>
</main>
<footer class="py-5"><div class="footer-top"><div class="container footer-social">
  <p class="footer-text">This website is hosted for demo purposes only.</p>
  <p class="footer-text">
    <small>session-id: {escape(session)} —
      request-id: {escape(request)}</small><br/>
    <small><b>Pod: </b>frontend-example</small>
  </p>
</div></div></footer>
<script src="/static/bootstrap.min.js"></script>
</body></html>"""


@pytest.mark.parametrize("count", range(5))
def test_recommendations_preserve_order_and_ignore_ad_link_and_header_style(count):
    products = PRODUCTS[:count][::-1]
    assert page_cards(page(SESSION, products), SESSION, DEFAULT_PRODUCT) == (REQUEST, products)
    assert assess(products, DEFAULT_PRODUCT, count) == ("ok", "")


@pytest.mark.parametrize(
    "products,reason",
    [
        ((), "count_mismatch"),
        (PRODUCTS[:2], "count_mismatch"),
        ((*PRODUCTS, "TEST000005"), "count_mismatch"),
        ((PRODUCTS[0], PRODUCTS[0]), "duplicate_product"),
        ((PRODUCTS[0], DEFAULT_PRODUCT), "current_product"),
        ((DEFAULT_PRODUCT, DEFAULT_PRODUCT), "current_product"),
    ],
)
def test_intact_cards_are_measured_even_when_the_number_or_composition_is_wrong(products, reason):
    request, cards = page_cards(page(SESSION, products), SESSION, DEFAULT_PRODUCT)
    assert (request, cards) == (REQUEST, products)
    assert assess(cards, DEFAULT_PRODUCT, 4) == ("violation", reason)


@pytest.mark.parametrize("expected", [-1, 5, 1.0, False, None])
def test_invalid_expectation_is_not_a_product_violation(expected):
    with pytest.raises(ValueError):
        assess((DEFAULT_PRODUCT,), DEFAULT_PRODUCT, expected)


@pytest.mark.parametrize(
    "request_id",
    ["", REQUEST[:-1], REQUEST + "-other", REQUEST + "/x", REQUEST + ".other", REQUEST.replace("-4", "-1")],
)
def test_request_identifier_requires_a_whole_uuid(request_id):
    with pytest.raises(ValueError):
        page_cards(page(SESSION, PRODUCTS, request=request_id), SESSION, DEFAULT_PRODUCT)


@pytest.mark.parametrize("session,product", [("another-session", DEFAULT_PRODUCT), (SESSION, PRODUCTS[0])])
def test_unrelated_cached_response_is_not_a_measurement(session, product):
    with pytest.raises(ValueError):
        page_cards(page(SESSION, PRODUCTS), session, product)


@pytest.mark.parametrize(
    "before,after",
    [
        ('<section class="recommendations">', '<section class="recommendations d-none">'),
        ('class="col-md-3"', 'class="col-md-3 invisible"'),
        ('<main role="main">', '<main role="main" hidden>'),
        ("<h5>", '<h5 aria-hidden="true">'),
        ("<h5>", '<h5 style="display:none">'),
        ("</head>", "<style>.recommendations{display:none}</style></head>"),
        ("</head>", '<base href="/other/"></head>'),
        ('class="row"', 'class="row" class="row"'),
        ('action="/cart"', 'action="/other"'),
        ('type="hidden"', 'type="text"'),
        ("Add To Cart", "Unavailable"),
        ("$10.00", ""),
        ("You May Also Like", "Other items"),
        ("Sample &amp; Co.", " "),
        (f'href="/product/{PRODUCTS[0]}"', 'href="/other"'),
        (f'<img alt="" src="{PICTURE}">', '<img alt="" src="/static/icons/unrelated.svg">'),
        ("</footer>", "<small>request-id: duplicate</small></footer>"),
        (" —", "</small><small>"),
        ("hosted for demo purposes only", "unrelated shop"),
        ("</html>", ""),
        ("</footer>", "</div>"),
    ],
)
def test_unrecognized_structure_cannot_masquerade_as_an_intact_page(before, after):
    text = page(SESSION, PRODUCTS)
    assert before in text
    with pytest.raises(ValueError):
        page_cards(text.replace(before, after, 1), SESSION, DEFAULT_PRODUCT)


@pytest.mark.parametrize("wrapper", ["details", "template", "noscript", "iframe", "script"])
def test_cards_under_a_closed_or_inert_wrapper_are_not_counted(wrapper):
    cards = _card(PRODUCTS[0])
    text = page(SESSION, PRODUCTS[:1]).replace(cards, f"<{wrapper}>{cards}</{wrapper}>")
    with pytest.raises(ValueError):
        page_cards(text, SESSION, DEFAULT_PRODUCT)


def test_nested_wrappers_cannot_count_one_link_twice_while_ignoring_the_other():
    first, second = map(_card, PRODUCTS[:2])
    text = page(SESSION, PRODUCTS[:2]).replace(first, f'<div class="col-md-3">{first}</div>')
    text = text.replace(second, second.replace("col-md-3", "other"))
    assert text.count('class="col-md-3"') == 2
    with pytest.raises(ValueError):
        page_cards(text, SESSION, DEFAULT_PRODUCT)


@pytest.mark.parametrize(
    "slot", ["", "<div>retry</div>", "<div><section class='recommendations'></section></div>"]
)
def test_only_the_intact_empty_slot_means_zero_recommendations(slot):
    text = page(SESSION, ()).replace("<div></div>", slot)
    with pytest.raises(ValueError):
        page_cards(text, SESSION, DEFAULT_PRODUCT)


@pytest.mark.parametrize("extra", ["<br>" * 4097, "<div>" * 50 + "</div>" * 50])
def test_excessive_node_count_or_depth_abstains_even_outside_the_recommendations(extra):
    text = page(SESSION, PRODUCTS).replace("<header>", "<header>" + extra)
    with pytest.raises(ValueError):
        page_cards(text, SESSION, DEFAULT_PRODUCT)
