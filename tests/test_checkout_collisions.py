"""Visible checkout evidence with synthetic timestamp collisions and overlapping log reads."""

import json
from copy import deepcopy

import pytest
from test_checkout_intervals import order, trace

from triage.checkout_intervals import analyze

SERVICES = ("frontend", "checkoutservice", "shippingservice", "paymentservice")
STAGES = ("frontend", "checkout", "shipping", "payment")
PAYMENT = "paymentservice"


def _stops_at(result, service):
    """Keep independently supported upstream timing and discard the ambiguous layer and its dependents."""
    assert result["rpc_linked"] is False and not result["discarded_calls"]
    assert "private-" not in json.dumps(result)
    depth = SERVICES.index(service)
    if not depth:
        assert result["state"] == "no_complete_checkout" and not result["samples"]
        return
    (sample,) = result["samples"]
    assert sample["unresolved"] == STAGES[depth] + "_missing_or_ambiguous"
    assert [key for key in STAGES if key + "_call" in sample] == list(STAGES[:depth])
    assert "payment_time_candidate_ms" not in sample
    assert "quote_done_to_charge" not in sample.get("cross_clock_candidate_ms", {})
    assert ("shipping_time_candidate_ms" in sample) == (depth >= 3)
    assert ("session_candidate_ms" in sample) == (depth >= 2)


@pytest.mark.parametrize(
    "service,index",
    [
        ("checkoutservice", 0),
        ("checkoutservice", 1),
        ("checkoutservice", 2),
        (PAYMENT, 0),
        (PAYMENT, 1),
    ],
)
@pytest.mark.parametrize("strict", [False, True])
def test_same_marker_and_time_with_different_message_suffix_is_a_competing_event(service, index, strict):
    sample = order()
    conflict = deepcopy(sample[service][index])
    conflict["message"] += " private-other-transaction"
    record = trace(sample, extras=[(service, [conflict])], filtered=(5,) if strict else ())
    _stops_at(analyze(record, unfiltered_only=strict), service)


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("original,replacement", [(True, 1), (1, 1.0), ("private-one", "private-two")])
def test_other_structured_fields_preserve_json_type_and_value(service, original, replacement):
    sample = order()
    event = sample[service][-1]
    event["context"] = {"items": [{"id": original}]}
    changed = deepcopy(event)
    changed["context"]["items"][0]["id"] = replacement
    _stops_at(analyze(trace(sample, extras=[(service, [changed])])), service)


@pytest.mark.parametrize("service", SERVICES)
def test_repeated_reads_match_despite_json_key_order(service):
    sample = order()
    for row in sample[service]:
        row["context"] = {"a": [True, 1], "b": None}
    reread = [dict(reversed(row.items())) for row in sample[service]]
    for row in reread:
        row["context"] = dict(reversed(row["context"].items()))
    record = trace(sample, extras=[(service, reread)])
    before = deepcopy(record)
    assert analyze(record) == analyze(trace(sample))
    assert record == before


@pytest.mark.parametrize("service", SERVICES)
def test_even_a_filtered_page_with_two_identical_events_can_veto_a_clean_page(service):
    sample = order()
    repeated = sample[service][0]
    record = trace(sample, extras=[(service, [repeated, repeated])], filtered=(5,))
    _stops_at(analyze(record, unfiltered_only=True), service)


def _same_tick():
    sample = order()
    sample[PAYMENT][1]["time"] = sample[PAYMENT][0]["time"]
    return sample


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("partial_first", [False, True])
def test_tied_payment_order_comes_from_the_complete_page(partial_first, strict):
    sample = _same_tick()
    full = sample[PAYMENT]
    short = full[1:]
    sample[PAYMENT] = short if partial_first else full
    extra = full if partial_first else short
    filtered = (4 if partial_first else 5,) if strict else ()
    record = trace(sample, extras=[(PAYMENT, extra)], filtered=filtered)
    (link,) = analyze(record, unfiltered_only=strict)["samples"]
    assert link["payment_call"] == (5 if partial_first else 4)
    assert link["payment_time_candidate_ms"] == {"charge": 0}


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("reversed_first", [False, True])
def test_tied_payment_with_conflicting_order_is_ambiguous_in_both_page_orders(reversed_first, strict):
    sample = _same_tick()
    if reversed_first:
        sample[PAYMENT].reverse()
    filtered = (4 if reversed_first else 5,) if strict else ()
    record = trace(sample, extras=[(PAYMENT, sample[PAYMENT][::-1])], filtered=filtered)
    _stops_at(analyze(record, unfiltered_only=strict), PAYMENT)


def test_tied_payment_reverse_is_not_repaired_using_a_charge_only_page():
    sample = _same_tick()
    full = sample[PAYMENT]
    sample[PAYMENT] = full[:1]
    _stops_at(analyze(trace(sample, extras=[(PAYMENT, full[::-1])])), PAYMENT)


@pytest.mark.parametrize("offset_ns", [-1, 0, 1])
def test_truncated_http_duration_has_an_open_upper_bound(offset_ns):
    sample = order()
    start, _, end = sample["frontend"]
    second = start["timestamp"].split(".")[0]
    start["timestamp"] = second + ".010000000Z"
    end["timestamp"] = f"{second}.{23_000_000 + offset_ns:09d}Z"
    end["http.resp.took_ms"] = 12
    result = analyze(trace(sample))
    if offset_ns < 0:
        (link,) = result["samples"]
        assert link["http_ms"] == 12 and link["payment_call"] == 4
    else:
        _stops_at(result, "frontend")


def test_float_http_status_cannot_establish_an_integer_success_code():
    sample = order()
    sample["frontend"][-1]["http.resp.status"] = 200.0
    _stops_at(analyze(trace(sample)), "frontend")
