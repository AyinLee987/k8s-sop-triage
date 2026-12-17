"""Cache annotations left by the pinned counter must not mask actual history changes."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_slice_draft import _logs
from test_cart_stream import _ARGS, _NAME, _choose, _plain, _step
from test_dispatch_response import _Model

from scripts import cart_stream_cache as cache
from scripts import cart_stream_dispatch as task
from scripts.cart_slice_dispatch import _batch
from triage import cart_stream


def _indexed():
    msg = _plain(_batch(_NAME, False, False))
    msg.provider_specific_fields = {"refusal": None}
    for i, call in enumerate(msg.tool_calls):
        call.index = i
    return msg


def _fresh():
    gate = cart_stream.CartStream([], **_ARGS)
    history = _step(gate)
    for i, message in enumerate(history):
        message["token_count"] = i
    return gate, history, _indexed()


def _inspect(gate, msg, split):
    if not split:
        gate.inspect_choices(Box(choices=[Box(message=msg)]))
        return
    choices = []
    for call in msg.tool_calls:
        part = deepcopy(msg)
        part.tool_calls = [call]
        choices.append(Box(message=part))
    gate.inspect_choices(Box(choices=choices))


@pytest.mark.parametrize("split", (False, True))
def test_cached_prefix_and_indices_do_not_change_the_selection(split):
    gate, history, msg = _fresh()
    before = deepcopy((history, msg))
    _inspect(gate, msg, split)
    result = _choose(gate, history, msg)
    assert result is not msg and gate.position == 2
    assert result.provider_specific_fields == {"refusal": None}
    assert [c.index for c in result.tool_calls] == [0, 1]
    assert (history, msg) == before


@pytest.mark.parametrize("invalid", (False, True, 1.0, -1, None, "0"))
@pytest.mark.parametrize("record", (0, 1))
def test_invalid_prior_cache_aborts_selection(record, invalid):
    gate, history, msg = _fresh()
    history[record]["token_count"] = invalid
    assert _choose(gate, history, msg) is msg and not gate.active


@pytest.mark.parametrize("where", ("call", "content", "pending", "function"))
def test_only_ignore_historical_top_level_token_counts(where):
    gate, history, msg = _fresh()
    if where == "call":
        history[0]["tool_calls"][0]["token_count"] = 1
    if where == "content":
        history[0]["content"] = "other"
    if where == "pending":
        msg.token_count = 1
    if where == "function":
        msg.tool_calls[0].function.token_count = 1
    assert _choose(gate, history, msg) is msg and gate.position is None


@pytest.mark.parametrize("split", (False, True))
@pytest.mark.parametrize("bad", (0, None, -1, True, 1.0, 2, "1", "missing", "nested"))
def test_indices_must_match_the_final_choice_order(split, bad):
    gate, history, msg = _fresh()
    call = msg.tool_calls[-1]
    if bad == "missing":
        del call.index
    elif bad == "nested":
        call.function.index = 1
    else:
        call.index = bad
    _inspect(gate, msg, split)
    assert _choose(gate, history, msg) is msg and gate.position is None


@pytest.mark.parametrize("fields", ({}, {"refusal": ""}, {"refusal": False}, {"refusal": None, "id": None}, []))
def test_refusal_exception_is_exact(fields):
    gate, history, msg = _fresh()
    msg.provider_specific_fields = fields
    _inspect(gate, msg, False)
    assert not gate.active and _choose(gate, history, msg) is msg


def test_cache_marker_tracks_the_changed_arguments():
    profile = cache.Profile("combined", None)
    batch = _batch(_NAME, False, False)
    profile.decorate(batch)
    before = deepcopy(batch)
    batch["token_count"] = cache._cost(batch)
    assert profile.visible(batch) == before
    batch["tool_calls"][1]["function"]["arguments"] += " "
    with pytest.raises(ValueError):
        profile.visible(batch)


def test_reject_source_drift_before_parsing(tmp_path):
    src = tmp_path / "llm.py"
    src.write_bytes(b"invalid %%%")
    with pytest.raises(ValueError):
        cache.load(src)


def test_modes_are_mutually_exclusive(tmp_path, monkeypatch):
    def unexpected(*a, **kw):
        pytest.fail("reproduction started")

    monkeypatch.setattr(task, "reproduce", unexpected)
    with pytest.raises(SystemExit) as stop:
        task.main(
            [
                "--source",
                "x",
                "--logs-source",
                "y",
                "--jq",
                "z",
                "--out",
                str(tmp_path / "out"),
                "--resume",
                "--cache-source",
                "other",
            ]
        )
    assert stop.value.code == 2


@pytest.mark.parametrize("view", ("wire", "full"))
@pytest.mark.parametrize("edit", ("signature", "cache", "missing", "index", "bool"))
def test_enclosing_serializer_cannot_inject_metadata(view, edit):
    class Outer(_Model):
        def model_dump(self, **kwargs):
            result = super().model_dump(**kwargs)
            if bool(kwargs) == (view == "wire"):
                last = result["tool_calls"][-1]
                if edit == "cache":
                    result["token_count"] = 4
                if edit == "missing":
                    del last["index"]
                if edit == "index":
                    last["index"] = 6
                if edit == "bool":
                    last["index"] = True
                if edit == "signature":
                    last["function"]["signature"] = "fixture"
            return result

    gate, history, msg = _fresh()
    pending = Outer(**vars(msg))
    _inspect(gate, pending, False)
    assert not gate.active and _choose(gate, history, pending) is pending


@pytest.mark.parametrize("index", (0, 1))
@pytest.mark.parametrize("inspect", (False, True))
def test_mixed_indices_cannot_leave_a_later_turn_eligible(index, inspect):
    gate = cart_stream.CartStream([], **_ARGS)
    msg = _indexed()
    del msg.tool_calls[index].index
    if inspect:
        _inspect(gate, msg, True)
        assert not gate.active
    assert _choose(gate, [], msg) is msg and not gate.active


@pytest.mark.parametrize("after", (None, 3))
def test_known_cache_cannot_change_or_disappear(after):
    gate = cart_stream.CartStream([], **_ARGS)
    history = [{"role": "user", "content": "test", "token_count": 4}]
    first = _plain(_logs()[0])
    assert _choose(gate, history, first) is first and gate.active
    if after is None:
        del history[0]["token_count"]
    else:
        history[0]["token_count"] = after
    msg = _indexed()
    assert _choose(gate, history + _logs(), msg) is msg and not gate.active
