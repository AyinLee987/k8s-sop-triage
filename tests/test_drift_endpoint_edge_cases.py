"""Independent counterexamples for recovery, not just a second use of its page parser."""

import json

import pytest
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_log_time import _time
from test_drift_endpoint_followup import _bad, _drive, _seen, _temporary
from test_drift_verified_prompt import _boundaries
from test_endpoint_port_fields import page
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_endpoint_retry import GUARDED
from test_tool_localization_query import _raw

from triage import endpoint_progress

_READY = ".items[]|{a:[.endpoints[]?.addresses[]?],r:[.endpoints[]?.conditions.ready]}"


def _at(*batches):
    stream = _drive(*batches)
    for _ in batches[:-1]:
        next(stream)
    return next(stream)


def test_contradictory_page_must_not_hide_a_valid_later_page():
    impossible = query(_READY, [{"a": ["192.0.2.1"], "r": []}])
    stream = _drive([_bad()], [impossible], [query(ADDRESS, OK)])
    next(stream)
    o, h, _ = next(stream)
    assert _seen(o, h)["pages"] == []
    assert _temporary(o, h) is None
    o, h, _ = next(stream)
    [valid] = _seen(o, h)["pages"]
    assert valid["issued"] == 3 and valid["fields"] == ["addresses"]


@pytest.mark.parametrize("ready", [None, True, False])
def test_one_endpoint_may_have_multiple_addresses_and_omitted_readiness(ready):
    o, h, _ = _at([_bad()], [query(_READY, [{"a": ["192.0.2.1", "192.0.2.2"], "r": [ready]}])])
    assert _seen(o, h)["pages"][0]["fields"] == ["addresses"]


@pytest.mark.parametrize("count", ["(.endpoints|length)", "(.endpoints|tostring|length)"])
@pytest.mark.parametrize("ports", [False, True])
def test_observe_first_error_with_count_without_authorizing_rewrite(count, ports):
    expr = (GUARDED if ports else IP).replace("{", "{n:" + count + ",", 1)
    later = page(".port", [8080]) if ports else query(ADDRESS, OK)
    o, h, _ = _at([query(expr, err=ITERATE if ports else BAD_IP)], [later])
    [first] = o.first_verified
    assert first["kind"] == ("nested_port_iteration" if ports else "address_index")
    [seen] = _seen(o, h)["pages"]
    assert seen["issued"] == 2 and seen["fields"] == (["port_number"] if ports else ["addresses"])
    assert _temporary(o, h)
    # Legacy repair and replay paths have not opted into extended evidence.
    assert not endpoint_progress.at_decision(h)


def _scoped(call, selector):
    result = call["result"]
    body = json.loads(result["data"])
    assert "label_selector" in body["scope"]
    result["params"]["label_selector"] = body["scope"]["label_selector"] = selector
    result["data"] = json.dumps(body)
    return call


@pytest.mark.parametrize("selector,match", [("app=a", True), ("app=b", False), ("app=a,app=b", False)])
def test_observing_a_count_does_not_skip_selector_binding(selector, match):
    expr = IP.replace("{", "{n:(.endpoints|length),", 1)
    first = _scoped(query(expr, err=BAD_IP), "app=a")
    other = _scoped(query(ADDRESS, OK), selector)
    actor, rows, _ = _at([first], [other])
    assert bool(_seen(actor, rows)["pages"]) is match


@pytest.mark.parametrize("reverse", [False, True])
def test_consistency_checked_within_each_slice_not_across_the_reply(reverse):
    # Totals can agree even though one slice contradicts its own member count.
    rows = [{"a": ["192.0.2.1"], "r": []}, {"a": ["192.0.2.2"], "r": [None, True]}]
    if reverse:
        rows.reverse()
    actor, h, _ = _at([_bad()], [query(_READY, rows)])
    assert _seen(actor, h)["pages"] == []


def test_no_empty_checks_against_non_address_port_fields():
    valid = query(
        ".items[]|{p:[.ports[]?|.port],r:[.endpoints[]?.conditions.ready]}", [{"p": [8080], "r": []}]
    )
    actor, h, _ = _at([query(GUARDED, err=ITERATE)], [valid])
    assert _seen(actor, h)["pages"][0]["fields"] == ["port_number"]


def test_new_reader_cannot_disable_verified_error_on_an_unrelated_page():
    # _boundaries itself reads each batch before yielding it. Include the
    # unknown field at delivery so this case tests independent readers.
    history = _raw([_bad()], [query(ADDRESS, OK), _time()])["messages"]
    i = next(i for i in (-1, -2) if history[i - 1]["name"] != "fetch_pod_logs")
    history[i - 1]["untrusted"] = True
    drive = _boundaries(history)
    next(drive)
    o, h, initial = next(drive)
    assert initial and initial[i] == h[i]
    old = _temporary(o, h, enabled=False)
    assert old and old[i] == h[i] and old != h
    assert _seen(o, h) is None
    assert _temporary(o, h) == old


@pytest.mark.parametrize("reread", [False, True])
def test_new_field_added_after_read_cannot_change_the_accepted_batch(reread):
    history = _raw([_bad()], [query(ADDRESS, OK), _time()])["messages"]
    drive = _boundaries(history)
    next(drive)
    o, h, initial = next(drive)
    assert initial
    i = next(i for i in (-1, -2) if h[i]["name"] != "fetch_pod_logs")
    changed = list(h)
    changed[i] = {**h[i], "untrusted": True}
    if reread:
        assert _temporary(o, changed, enabled=False) is None
        assert _seen(o, changed) is None and _temporary(o, changed) is None
        assert _temporary(o, h, enabled=False) == initial
    answer = _model(history[-1])
    _inspect(o, answer)
    _choose(o, changed, answer, tools=_tools())
    assert o.current is None and o.latest is None and o.observed == 2
