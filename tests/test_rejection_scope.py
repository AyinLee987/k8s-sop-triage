"""One request can explain at most its own 500. Synthetic raw frontend lines."""

import json
from types import SimpleNamespace

import pytest
from test_observation_integrity import completed, observe, refused

from triage import remediate
from triage.kube import KubeResult

METHOD = "http.req.method"
END = "2026-01-01T00:00:01.012000000Z"
START = "2026-01-01T00:00:01.000000000Z"
DETAIL = (
    "failed to complete the order: rpc error: code = Internal desc = failed to charge card: "
    "could not charge the card: rpc error: code = Code(400) desc = Sorry, we cannot process "
    "visa_electron credit cards. Only VISA or MasterCard is accepted."
)


def pair(key="payment"):
    shared = {"session": "shopper", METHOD: "POST"}
    error = {**refused(key), **shared, "error": DETAIL, "timestamp": START}
    failure = {**completed(key, 500), **shared, "timestamp": END}
    return error, failure


@pytest.mark.parametrize(
    "time",
    [
        START,
        END,
        "2026-01-01T00:00:00.999000001Z",
        "2026-01-01T08:00:01.012000000+08:00",
        "2025-12-31T19:00:01.000000000-05:00",
    ],
)
def test_thirteen_millisecond_boundary_is_exclusive_and_offsets_preserve_nanoseconds(time):
    error, done = pair()
    error["timestamp"] = time
    obs = observe(done, completed("ok"), error, error)
    assert obs["resolved"] and obs["card_rejected"] == 1 and obs["checkout_failed"] == 1


@pytest.mark.parametrize(
    "change",
    [
        {"session": "someone else"},
        {"session": None},
        {"session": ["shopper"]},
        {METHOD: "GET"},
        {METHOD: None},
        {"http.resp.status": 400},
        {"timestamp": "2026-01-01T00:00:00.999000000Z"},  # 13 ms before end
        {"timestamp": "2026-01-01T00:00:01.012000001Z"},  # 1 ns after end
        {"timestamp": "2025-12-31T23:59:45Z"},
        {"timestamp": None},
        {"timestamp": "invalid"},
        {"timestamp": START[:-1] + "-00:00"},
        {"error": DETAIL.replace("Code(400)", "Unavailable")},
        {"error": DETAIL + " This was not the cause."},
        {"error": "database unavailable: cached response: " + DETAIL},
        {"error": "cannot process VISA credit cards"},
    ],
)
def test_wrong_identity_time_status_or_reason_never_credits_a_card(change):
    error, done = pair()
    obs = observe(completed("ok"), done, {**error, **change})
    assert obs["http_500"] == 1 and obs["card_rejected"] == 0 and not obs["resolved"]


@pytest.mark.parametrize("field", ["session", "timestamp", METHOD])
@pytest.mark.parametrize("index", [0, 1])
def test_an_asymmetric_legacy_omission_cannot_join_two_different_formats(field, index):
    rows = pair()
    del rows[index][field]
    obs = observe(completed("ok"), *rows)
    assert obs["card_rejected"] == 0 and not obs["resolved"]


@pytest.mark.parametrize("change", [{"error": "Unavailable"}, {"http.req.path": "/cart"}, {"timestamp": END}])
def test_a_conflicting_error_cannot_be_ignored_by_picking_the_refusal(change):
    valid, done = pair()
    other = {**valid, **change}
    for rows in ([valid, done, other], [other, valid, done]):
        stats = observe(*rows, completed("ok"))
        assert stats["card_rejected"] == 0 and not stats["resolved"]


def test_a_second_poll_must_not_silently_drop_a_conflicting_error():
    error, done = pair()
    early = [done, {**error, "error": "rpc Unavailable"}]
    late = [error, done, completed("ok"), *[completed(f"page{i}", path="/") for i in range(30)]]
    polls = iter(KubeResult(True, "\n".join(map(json.dumps, p))) for p in (early, late))
    result = remediate.observe(
        SimpleNamespace(_run=lambda *_: next(polls)), "t", min_seconds=15, max_seconds=15, sleep=lambda _: None
    )
    assert not result["resolved"] and not result["card_rejected"]


def test_anonymous_legacy_estimate_cannot_credit_other_sessions_or_explicitly_outside_times():
    error, done = pair(None)
    for change in ({"session": "other"}, {"timestamp": "2026-01-01T00:00:31Z"}, {METHOD: "GET"}):
        obs = observe(done, completed(), {**error, **change})
        assert obs["legacy_card_rejected"] == obs["card_rejected"] == 0 and not obs["resolved"]


def test_checkout_get_cannot_supply_the_only_success():
    stats = observe({**completed("ok"), METHOD: "GET"})
    assert not stats["resolved"] and not stats["checkout_succeeded"]


@pytest.mark.parametrize(
    "change",
    [
        {"level": "warn"},
        {"severity": "error", "level": "info"},
        {"container": "worker"},
        {"container_name": "worker"},
    ],
)
def test_explicit_wrong_source_or_level_cannot_excuse_a_checkout(change):
    error, done = pair()
    obs = observe({**error, **change}, done, completed("ok"))
    assert not obs["resolved"] and obs["card_rejected"] == 0


def test_ambiguous_additional_error_only_vetoes_outer_affected_ids():
    error, done = pair()
    bad = '{"message":"request error","http.req.id":"payment","http.req.id":"other","error":"unavailable"}'
    stats = observe(done, error, bad, completed("ok"))
    assert not stats["resolved"] and stats["card_rejected"] == 0
    unrelated = bad.replace('"payment",', '"another","meta":{"http.req.id":"payment"},')
    assert observe(done, error, unrelated, completed("ok"))["resolved"]


@pytest.mark.parametrize("field", ["container", "container_name"])
def test_a_foreign_container_cannot_supply_the_only_success(field):
    stats = observe({**completed("elsewhere"), field: "worker"})
    assert stats["invalid_requests"] == 1 and not stats["resolved"]
