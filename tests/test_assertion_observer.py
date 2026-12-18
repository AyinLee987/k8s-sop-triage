"""The unchanged provider message may contain one public claim and many tool calls."""

from copy import deepcopy

import pytest
from test_cart_request_review import messages
from test_cart_stream import _ARGS
from test_decision_assertion import CODE, _claim, _page, pair
from test_decision_observer import _choose, _inspect, _tools
from test_decision_preview_observer import _model

from triage import assertion_observer as detector
from triage import decision_drift


def _batch(*pages):
    rows = messages(*(pages or [_page(*pair())]), _page(*pair("private-a")), _page(*pair("private-b")))
    rows[-4]["tool_calls"] += rows.pop(-2)["tool_calls"]
    rows[-3]["content"] = _claim()
    return rows


def _new(rows, *, witness=False):
    obs = detector.AssertionObserver([], allow_witness=witness, **_ARGS)
    first = _model(rows[0])
    _inspect(obs, first)
    _choose(obs, [], first, tools=_tools())
    assert obs.assertion == {"turn": 1, "state": "missing"} and obs.first_refuted is None
    return obs


def _input(obs, h, n=1024):
    return obs.next_assertion_input(h, compacted=False, max_added_bytes=n)


def test_single_choice_multiple_tool_calls_and_detached_first_refutation():
    h = _batch()
    obs = _new(h)
    model = _model(h[-3])
    _inspect(obs, model)
    assert obs.current is obs.assertion is obs.first_refuted is None
    assert not _input(obs, h[:-3])
    _choose(obs, h[:-3], model, tools=_tools())
    assert obs.current == decision_drift.pending(h[:-2], compacted=False)
    assert obs.first_action == [] and obs.assertion == obs.first_refuted
    assert obs.assertion["state"] == "refuted" and obs.assertion["turn"] == 2
    obs.assertion["issued"] = 9000
    obs.first_refuted["issued"] = 100
    assert obs.first_refuted["issued"] == 1
    final = _model({"role": "assistant", "content": _claim(2)})
    _inspect(obs, final)
    assert obs.first_refuted is obs.assertion is None
    _choose(obs, h, final)
    assert obs.first_refuted["issued"] == 1 and obs.assertion is None
    _choose(obs, h, final)
    assert obs.first_refuted is None


def test_folded_text_across_multiple_choices_is_never_a_verified_declaration():
    h = _batch()
    obs = _new(h)
    parts = [
        _model({"role": "assistant", "content": text, "tool_calls": [call]})
        for call, text in zip(h[-3]["tool_calls"], [_claim()[:9], _claim()[9:]], strict=True)
    ]
    _inspect(obs, *parts)
    _choose(obs, h[:-3], _model(h[-3]), tools=_tools())
    assert obs.current and obs.first_refuted is obs.assertion is None


@pytest.mark.parametrize(
    "damage", ["changed", "reordered", "incomplete", "unknown", "prior", "compact", "skipped"]
)
def test_unverified_choice_cannot_announce_an_error(damage):
    h = _batch()
    obs = _new(h)
    model = _model(h[-3])
    if damage != "skipped":
        _inspect(obs, model, reason="length" if damage == "incomplete" else None)
    if damage == "changed":
        model.content = _claim(1, "some")
    if damage == "reordered":
        model.tool_calls.reverse()
    if damage == "prior":
        h[0]["content"] = "different"
    _choose(obs, h[:-3], model, tools=[] if damage == "unknown" else _tools(), compacted=damage == "compact")
    assert obs.assertion is obs.first_refuted is None


def test_optional_witnesses_and_verification_failure_never_block_transmission(monkeypatch):
    h = _batch(_page(pair("private", **{"http.req.path": "/unsupported"})[1], pair()[1]))
    for mode in (False, True, None):
        obs = _new(h, witness=mode)
        model = _model(h[-3])
        _inspect(obs, model)
        if mode is None:
            monkeypatch.setattr(detector.decision_assertion, "check", lambda *a, **kw: 1 / 0)
        _choose(obs, h[:-3], model, tools=_tools())
        assert obs.current and obs.first_action == []
        if mode is None:
            assert obs.assertion is None
        else:
            assert obs.assertion["state"] == ("refuted" if mode else "unverifiable")


def test_label_bound_to_issued_call_in_reversed_batch_is_identical_for_opposite_codes():
    h = _batch(_page(pair("private-ok", **{CODE: 200})[1]), _page(*pair()))
    h[0]["tool_calls"] += h.pop(2)["tool_calls"]
    h[1], h[2] = h[2], h[1]
    rows = h[:-3]
    rows[1]["token_count"] = rows[2]["token_count"] = 10
    obs = _new(h)
    prior = deepcopy(rows)
    limit = sum(len(detector._label(n).encode("utf8")) for n in (1, 2))
    assert _input(obs, rows, limit - 1) is None
    copy = _input(obs, rows, limit)
    assert copy and rows == prior
    for i, n in enumerate([2, 1], 1):
        assert copy[i]["content"] == rows[i]["content"] + detector._label(n)
        assert "token_count" not in copy[i] and rows[i]["token_count"] == 10
    assert detector._label(1).replace("1", "2") == detector._label(2)
    assert not _input(obs, copy, limit * 2)
    copy[0]["tool_calls"].clear()
    assert rows == prior
    model = _model(h[-3])
    _inspect(obs, model)
    _choose(obs, rows, model, tools=_tools())
    assert obs.assertion["state"] == "supported"


@pytest.mark.parametrize(
    "mode", ["prompt", "existing", "missing", "invalid", "shortened", "prior", "unfinished"]
)
def test_untrusted_history_does_not_get_a_label(mode):
    h = _batch()
    obs = _new(h)
    rows = h[:-3]
    if mode == "existing":
        rows[-1]["content"] += detector._MARK
    if mode == "prompt":
        rows[-1]["content"] += detector.drift_prompt._MARK
    if mode == "missing":
        rows.pop()
    if mode == "invalid":
        rows[-1]["token_count"] = 1.0
    if mode == "prior":
        rows[0]["content"] = "changed"
    if mode == "unfinished":
        _inspect(obs, _model(h[-3]))
    assert obs.next_assertion_input(rows, compacted=mode == "shortened", max_added_bytes=1024) is None
