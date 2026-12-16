"""Even a valid error/completion pair cannot certify the other lines on a page."""

import json

import pytest
from test_cart_reply_guards import POD, _page, _pair, _raw
from test_turn_replay import project

from triage import cart_rpc_review, trajectory


def _present(raw):
    (event,) = project(raw)
    assert event["response"] == "verified"
    return "cart_reply" in event, bool(cart_rpc_review.inspect(raw, trajectory.review(raw)))


@pytest.mark.parametrize(
    "line",
    [
        "- Pod: another",
        "  * NAMEspaces : elsewhere",
        f"{POD}/server: - Pod: other",
        "- Container: another",
        " - Container(s): Multiple containers",
        "  Container Name : sidecar",
        " LOG SOURCE: something else",
        "LOG QUERY METADATA",
        "frontend-wrong/server: {}",
        f"{POD}/sidecar: {{}}",
        f"{POD}/server: {POD}/server: {{}}",
        f" {POD}/server: {{}}",
    ],
)
@pytest.mark.parametrize("first", [False, True])
def test_bad_origin_before_or_after_the_actual_pair_blocks_both_readers(line, first):
    rows = [*_pair()]
    rows.insert(0 if first else len(rows), line)
    assert _present(_raw(_page(*rows))) == (False, False)


@pytest.mark.parametrize(
    "alias", ["frontend-shippingservice-aaa", "frontend-cartservice", "frontend-x-redis-cart-y"]
)
def test_pod_remains_ambiguous_even_when_echo_and_footer_agree(alias):
    params, body = _page(*_pair())
    params["pod_name"] = alias
    assert _present(_raw((params, body.replace(POD, alias)))) == (False, False)


@pytest.mark.parametrize("prefix", ["", f"{POD}/server: "])
def test_allow_exact_target_and_other_services_in_messages(prefix):
    error, done = _pair()
    extra = {"message": "shippingservice request; Container: another, Pod: somewhere"}
    raw = _raw(_page(*(prefix + json.dumps(row) for row in (extra, error, done))))
    assert _present(raw) == (True, True)


def test_mixed_page_keeps_its_veto_for_an_earlier_pair_but_does_not_change_the_previous_turn():
    error, done = _pair()
    raw = _raw(_page(error, done), _page("- Pod: elsewhere", {**done, "http.resp.status": 200}))
    first, second = project(raw)
    assert "cart_reply" in first and "cart_reply" not in second
    assert not cart_rpc_review.inspect(raw, trajectory.review(raw))
