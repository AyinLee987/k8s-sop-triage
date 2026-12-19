"""Compare the one-call cart cautions with the untouched verified-input path."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_cart_counts import _all, _join
from test_drift_verified_prompt import _boundaries, _tails
from test_log_arguments import FIXED
from test_route_counts import GET, create, empty, success
from test_tool_localization_query import _raw

from scripts import cart_stream_dispatch as loop
from scripts import drift_cart_prompt as wire
from triage import decision_cart_counts, drift_prompt


def _trial(*, extra=False):
    rows = _join(_all())
    h = [{"role": "system", "content": "start"}, {"role": "user", "content": "question"}, *rows]
    if extra:
        log = _raw([_time({**FIXED, "start_time": "-300", "end_time": "null", "filter": None})])["messages"]
        call = log[2]["tool_calls"][0]
        assert call["id"] not in {item["id"] for item in h[2]["tool_calls"]}
        h[2]["tool_calls"].append(call)
        h.append(log[3])
    for call in h[2]["tool_calls"]:
        call["type"] = "function"
    for i, m in enumerate(h[3:]):
        m["token_count"] = 20 + i
    h.append({"role": "assistant", "content": "finished"})
    return next(_boundaries(h))


def _read(actor, rows, max_bytes=1024, *, flag=True, repair=False):
    before = deepcopy((rows, actor.first_verified, actor.current))
    result = actor.next_verified_input(
        rows, compacted=False, max_added_bytes=max_bytes, cart_counts=flag, repair_guidance=repair
    )
    assert before == (rows, actor.first_verified, actor.current)
    return result


def test_reversed_arrival_anchor_is_the_higher_issued_number_not_the_last_receipt():
    actor, rows, old = _trial()
    assert _read(actor, rows, flag=False) is _read(actor, rows, flag=1) is old is None
    first = _read(actor, rows)
    a, b = _tails(rows, first)
    assert "#4 " in a and "#2 " in a and "三位数" in a
    assert "#3 " in b and "#1 " in b and "三位数" not in b
    assert "token_count" not in first[3] and "token_count" not in first[4]
    assert first[5:] == rows[5:] and not actor.first_verified
    assert _read(actor, first) is None
    assert _read(actor, rows[:-1]) is None
    assert actor.next_verified_input(rows, compacted=True, max_added_bytes=1024, cart_counts=True) is None
    first[3]["content"] = "modified"
    assert _read(actor, rows)[3] != first[3]


def test_no_old_verified_notice_or_guidance_is_removed_to_make_room_for_counts(monkeypatch):
    actor, rows, baseline = _trial(extra=True)
    assert baseline
    original = _read(actor, rows, 4096, flag=False, repair=True)
    assert original != baseline
    complete = _read(actor, rows, 4096, repair=True)
    budget = sum(len(t.encode()) for t in _tails(rows, complete))
    assert complete != original
    assert _read(actor, rows, budget, repair=True) == complete
    assert _read(actor, rows, budget - 1, repair=True) == original
    monkeypatch.setattr(decision_cart_counts, "review", lambda *_: 1 / 0)
    assert _read(actor, rows, budget, repair=True) == original


def test_pure_cart_copy_is_rejected_as_input_at_every_phase():
    from test_decision_stream import _BAD
    from test_drift_batch_stream import _run, _wire
    from test_drift_step_stream import _line, _serve

    actor, rows, old = _trial()
    modified = _read(actor, rows)
    assert (
        old is None and modified and all(drift_prompt._VERIFIED not in m.get("content", "") for m in modified)
    )
    original, replayed, repeated = _run(_wire(rows), _wire(modified), _wire(rows))
    assert original == repeated and original["state"] == "ready"
    assert replayed == _BAD
    draft = deepcopy(rows[2])
    draft["tool_calls"] = draft["tool_calls"][:1]
    draft["tool_calls"][0]["id"] = "next"
    for phase, tail in (
        ("replies", []),
        ("tools", [draft]),
        ("answer", [{"role": "assistant", "content": "finished"}]),
    ):
        good = _line(rows + tail, phase)
        first, invalid, last = _serve(good, _line(modified + tail, phase), good)
        assert first == last and first["state"] == "ready"
        assert invalid == _BAD
    assert _read(actor, rows) == modified


def test_old_pair_is_not_shown_on_the_following_input_and_no_partial_pair_is_sent():
    h = create(success(GET, three=True), empty(), success("GET /"))["messages"]
    assert decision_cart_counts.possible(h[:-3]) and not decision_cart_counts.possible(h[:-1])
    assert not decision_cart_counts.possible(None)
    assert drift_prompt._prepare(h[:2], 4096, verified=True, cart_counts=True) is None
    assert drift_prompt._prepare(h[:4], 4096, verified=True, cart_counts=True)
    assert drift_prompt._prepare(h[:-1], 4096, verified=True, cart_counts=True) is None
    assert drift_prompt._prepare(h[:4], 4096, verified=False, cart_counts=True) is None
    h[1]["content"] += drift_prompt._CART
    assert drift_prompt._prepare(h[:4], 4096, verified=True, cart_counts=True) is None


@pytest.mark.parametrize(
    "fault", ["note", "extra", "counter", "missing", "peer", "history", "unbudgeted", None]
)
def test_verify_delivered_content_only_at_the_planned_positions(fault):
    actor, rows, _ = _trial()
    records = actor.cart_count_checks(rows, compacted=False)
    plan = wire._changes(rows, [{"through_turn": 1, **v} for v in records["pairs"]])[2]
    new = _read(actor, rows)
    if fault == "note":
        new[3]["content"] += "forged"
    if fault == "extra":
        new[5]["content"] += "extra"
    if fault == "counter":
        new[4]["token_count"] = 0
    if fault == "missing":
        new[3] = rows[3]
    if fault == "peer":
        new[3], new[4] = new[4], new[3]
    if fault == "history":
        new[1]["content"] = "other"
    if fault == "unbudgeted":
        key = rows[3]["tool_call_id"]
        plan[key] += "!" * 1025
        new[3]["content"] += "!" * 1025
    if fault:
        with pytest.raises(ValueError):
            wire._verify(rows, rows, new, plan)
    else:
        assert wire._verify(rows, rows, new, plan) == sum(len(s.encode()) for s in plan.values())


@pytest.mark.parametrize("enabled,verified", [(1, True), ("yes", True), (True, False)])
def test_unsupported_replay_modes_never_enable_cart(monkeypatch, enabled, verified):
    monkeypatch.setattr(loop.overlay, "checked", lambda *args, **kwargs: "")
    with pytest.raises(ValueError):
        loop._compile(None, True, shadow=True, verified_prompt=verified, cart_counts=enabled)
