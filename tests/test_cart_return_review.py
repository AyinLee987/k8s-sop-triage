"""Matched unary call evidence, partial observations and conflicting probes."""

import json
from copy import deepcopy
from itertools import product

import pytest
from test_cart_connection import panel as sequences
from test_cart_returns import rows

from experiments.business import cart_return_review as lab
from triage import quote_receiver as receiver

_U = "Unimplemented"


def view(index, **changes):
    return {**lab.project(rows()[index], bound=True, single=True), **changes}


def test_actionable_results_and_independent_abstentions_across_two_panels():
    fresh, old = rows(), sequences()
    original = deepcopy((fresh, old))
    report = lab.measure(fresh, old)
    assert (fresh, old) == original
    assert lab.measure(fresh[::-1], old) == report
    assert report["summary"] == {
        "requests": 7,
        "failures": 6,
        "verified_other_receiver": 2,
        "localized_changes_or_returns": 4,
        "legacy_requests": 28,
        "legacy_failures": 17,
        "legacy_method_entered_without_returns": 3,
        "legacy_attributed_returns": 0,
        "mask_checks_including_full": 448,
        "unexpected_events": 0,
        "rejected_scope_checks": 140,
    }
    assert report["legacy_failure_reach"] == {"unregistered": 11, "method": 3, "interceptor_only": 3}
    assert [r["localized_changes_or_returns"] for r in report["omissions"]] == [4, 4, 4, 3, 2, 2, 3]
    assert not any(
        s in json.dumps(report) for s in ("hipstershop", "request_id", "configured", "dial", "rpc error")
    )


def test_only_independently_linked_observations_reach_decision(monkeypatch):
    original = receiver.review
    fields = {
        "bound",
        "single",
        "tap",
        "registered",
        "intercepted",
        "handled",
        "method_return",
        "dispatch_return",
        "inner_client",
        "caller",
    }
    calls = []

    def track(v):
        assert set(v) == fields
        calls.append(deepcopy(v))
        return original(v)

    monkeypatch.setattr(receiver, "review", track)
    lab.measure(rows(), sequences())
    assert len(calls) == 448 + 28 + 140
    assert calls[:7] == [view(i) for i in range(7)]


def test_old_entered_method_is_indistinguishable_from_two_rewrites():
    legacy = lab.project(sequences()[-1][1], bound=True, single=True, legacy=True)
    for i in (3, 4, 5):
        assert legacy == view(i, method_return=None, dispatch_return=None, inner_client=None)
    note = receiver.review(legacy)
    assert note["events"] == [] and note["reach"] == "method"
    assert "尚不能定位" in receiver.describe(note)
    assert receiver.review(view(0))["reach"] == "unregistered"
    assert "未注册配送" in receiver.describe(receiver.review(view(0)))
    assert receiver.review(view(2, handled=None))["events"] == []
    assert receiver.review(view(2, intercepted=None, dispatch_return=None))["reach"] == "no_method"


def test_new_unseen_fault_between_dispatch_and_client_needs_both_observations():
    middle = view(5, inner_client=_U)
    assert receiver.review(middle)["events"] == ["dispatch_to_client"]
    assert "两处之间" in receiver.describe(receiver.review(middle))
    for index, field in [(4, "dispatch_return"), (5, "inner_client")]:
        partial = dict(middle, **{field: None})
        assert partial == view(index, **{field: None})
        assert receiver.review(partial)["events"] == []


def test_request_identity_must_be_checked_before_projection():
    old, new = sequences()[-1][1:3]
    mixed = {**rows()[-1], "rpcs": old["rpcs"]}
    assert new["rpcs"] == rows()[-1]["rpcs"]
    assert receiver.review(lab.project(mixed, bound=False, single=True)) is None
    # Once identities have been thrown away a wrong caller assertion is
    # indistinguishable from a real client-side status rewrite.
    assert lab.project(mixed, bound=True, single=True) == view(5)


def test_getquote_status_does_not_come_from_http_or_last_rpc():
    row = rows()[-1]
    row["http"] = 500
    row["rpcs"][-1]["status"] = _U
    note = receiver.review(lab.project(row, bound=True, single=True))
    assert note["caller"] == "OK" and not note["events"]
    for entries in ([], row["rpcs"] * 2):
        with pytest.raises(ValueError):
            lab.project({**row, "rpcs": entries}, bound=True, single=True)
    for field in ("method_return", "dispatch_return", "inner_client"):
        with pytest.raises(ValueError):
            lab.project({**row, field: ""}, bound=True, single=True)


@pytest.mark.parametrize(
    "codes", tuple(product((None, "OK", _U), (None, "OK", _U), (None, "OK", _U), ("OK", _U)))
)
def test_every_transition_is_local_even_with_recoveries_and_multiple_errors(codes):
    m, d, i, c = codes
    note = receiver.review(view(3, method_return=m, dispatch_return=d, inner_client=i, caller=c))
    assert note["caller"] == c
    positions = ["method_return", "method_to_dispatch", "dispatch_to_client", "after_inner_client"]
    pairs = zip(("OK", m, d, i), (m, d, i, c), strict=True)
    assert note["events"] == [p for p, pair in zip(positions, pairs, strict=True) if pair == ("OK", _U)]
    assert "GetQuote" in receiver.describe(note)


@pytest.mark.parametrize(
    "changes",
    [
        {"bound": False},
        {"single": 0},
        {"bound": 1},
        {"tap": True},
        {"tap": 0},
        {"tap": None},
        {"tap": 1.0},
        {"registered": ["shippingservice"]},
        {"registered": "frontend"},
        {"registered": "paymentservice"},
        {"handled": False},
        {"intercepted": True},
        {"intercepted": 0},
        {"handled": 0},
        {"handled": 2},
        {"method_return": ""},
        {"dispatch_return": "Unavailable"},
        {"caller": None},
        {"caller": 1},
        {"inner_client": []},
        {"case": "handler"},
        {"receiver": "shippingservice"},
        {"expected": "handler"},
        {"configured": 1},
    ],
)
def test_invalid_and_leaky_inputs_fail_closed(changes):
    assert receiver.review(view(3, **changes)) is None
    assert "先核对" in receiver.describe(None)


def test_bound_and_valid_counters_required_even_for_missing_returns():
    assert receiver.review(view(3, method_return=None, dispatch_return=None, intercepted=0)) is None
    for key in view(0):
        data = view(0)
        data.pop(key)
        assert receiver.review(data) is None
    for x in (None, [], "x", 0):
        assert receiver.review(x) is None
    assert receiver.review(view(0, dispatch_return=_U)) is None
    assert receiver.review(view(0, registered=None))["registered"] is None
    assert receiver.review(view(2, handled=None, dispatch_return=None))["reach"] == "unknown"


def test_replay_must_reproduce_no_overwrite_and_no_build_output(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(lab.cart_connection, "capture", lambda src: sequences())
    monkeypatch.setattr(lab.cart_returns, "capture", lambda src: rows())
    target = tmp_path / "output.json"
    args = ["--source", "unused", "--out", str(target), "--repeats", "2"]
    lab.main(args)
    data = target.read_bytes()
    assert json.loads(data)["repeats"] == 2
    with pytest.raises(SystemExit):
        lab.main(args)
    assert target.read_bytes() == data
    bad = sequences()
    bad[-1][2]["registered"] = "private"
    monkeypatch.setattr(lab.cart_connection, "capture", lambda src: bad)
    other = tmp_path / "new.json"
    with pytest.raises(SystemExit):
        lab.main(["--source", "unused", "--out", str(other)])
    assert not other.exists() and "private" not in capsys.readouterr().err
    for count in (True, 0, 21):
        with pytest.raises(ValueError):
            lab.run(None, count)
