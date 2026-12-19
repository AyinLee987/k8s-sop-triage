"""Read-only submission checks use the selected SDK choice before it is appended."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_decision_series import EXACT, _pending, root
from test_diagnosis_draft import answer, broken
from test_drift_route_checks import _messages, _product_pages

from triage import decision_drift, drift_answer, drift_prompt
from triage.decision_drift_observer import DriftObserver


def _ready(*, check=True):
    messages = _messages(*_product_pages())
    h = [{"role": "user", "content": "private question", "token_count": 9}, *messages]
    for m in h[1:-1:2]:
        m["tool_calls"][0]["type"] = "function"
    actor = DriftObserver(h[:1], check_answer=check, **_ARGS)
    for i in (1, 3):
        model = _model(h[i])
        _inspect(actor, model)
        assert actor.answer_checks is None
        _choose(actor, h[:i], model, tools=_tools())
        assert actor.active and actor.answer_checks is None
        actor.current.clear()
    return actor, h[:-1], _model(h[-1])


def test_terminal_check_is_available_immediately_without_reopening_a_tool_preview():
    actor, h, model = _ready()
    _inspect(actor, model)
    assert actor.answer_checks is None
    _choose(actor, h, model)
    expected = drift_prompt.verified_step(
        [*h, {"role": "assistant", "content": model.content}],
        phase="answer",
        compacted=False,
        with_checks=True,
    )["answer_checks"]
    assert not actor.active and actor.answer_checks == expected
    assert actor.first_request_changes(h, model, compacted=False) is None
    assert actor.preview_revision_table(h, model, issued=1, compacted=False) is None
    assert actor.answer_checks["routes"]["fields"][0]["rows"][0]["base"]["issued"] == 1
    actor.current.clear()
    actor.answer_checks["routes"]["fields"].clear()
    assert actor.answer_checks == expected
    _choose(actor, h, model)
    assert actor.answer_checks is actor.current is None


@pytest.mark.parametrize("check", [False, None, 1, "yes", {}])
def test_disabled_unless_explicit(check, monkeypatch):
    monkeypatch.setattr(drift_answer, "_checks", lambda *_: pytest.fail("unexpected extended check"))
    actor, h, model = _ready(check=check)
    _inspect(actor, model)
    _choose(actor, h, model)
    assert actor.answer_checks is None and actor.current is not None
    assert not actor.active


@pytest.mark.parametrize(
    "mode", ["compacted", "unseen", "duplicate", "choice", "history", "missing", "signature", "incomplete"]
)
def test_invalid_selection_never_produces_a_report(mode):
    actor, h, model = _ready()
    if mode != "unseen":
        _inspect(actor, model, reason="length" if mode == "incomplete" else "stop")
    if mode == "duplicate":
        _inspect(actor, model)
    elif mode == "choice":
        model.content += " "
    elif mode == "history":
        h[0]["content"] += " "
    elif mode == "signature":
        model.provider_specific_fields = {"signature": "private"}
    elif mode == "missing":
        h.pop()
    _choose(actor, h, model, compacted=mode == "compacted")
    assert not actor.active and actor.answer_checks is None


def test_failed_optional_reader_preserves_action_and_delivery(monkeypatch):
    def failed(*args):
        raise RuntimeError("private")

    monkeypatch.setattr(drift_answer, "_checks", failed)
    h = [{"role": "user", "content": "private"}]
    actor = DriftObserver(h, check_answer=True, **_ARGS)
    msg = _pending(root(explains=EXACT))
    model = _model(msg)
    _inspect(actor, model)
    _choose(actor, h, model)
    assert actor.answer_checks is None
    assert actor.first_verified[0]["kind"] == "median_conflict"
    assert actor.current == decision_drift.pending([*h, msg], compacted=False)


def test_unreadable_draft_keeps_positions_and_discards_previous_display_on_inspection():
    actor = DriftObserver([], check_answer=True, **_ARGS)
    model = _model({"role": "assistant", "content": answer(broken())})
    _inspect(actor, model)
    _choose(actor, [], model)
    copy = deepcopy(actor.answer_checks)
    assert copy["format"]["punctuation"]["locations"] and copy["routes"]["state"] == "not_checked"
    _inspect(actor, model)
    assert actor.answer_checks is None
