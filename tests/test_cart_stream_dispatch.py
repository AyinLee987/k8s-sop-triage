"""Check choice folding and experiment invariants without a client, shell or pinned package."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest
from test_cart_stream import _ARGS, _NAME, _choose, _plain, _step

from scripts import cart_stream_dispatch as task
from scripts import cart_stream_source as overlay
from triage import cart_stream


@pytest.mark.parametrize("which", ("message", "tool", "function", "plain"))
@pytest.mark.parametrize("index", (0, 1))
@pytest.mark.parametrize("wrapped", (True, False))
def test_inspect_before_folding_a_secondary_choice(which, index, wrapped):
    stream = cart_stream.CartStream([], **_ARGS)
    history = _step(stream)
    batch = task.study._batch(_NAME, wrapped, False)
    choices = [Box(message=_plain({**batch, "tool_calls": [c]})) for c in batch["tool_calls"]]
    part = choices[index].message
    call = part.tool_calls[0]
    if which != "plain":
        target = {"message": part, "tool": call, "function": call.function}[which]
        target.provider_specific_fields = {"signature": "fixture"}
    before = deepcopy(choices)
    stream.inspect_choices(Box(choices=choices))
    assert choices == before
    # A folded batch alone no longer exposes a secondary choice's envelope.
    first = _plain(batch)
    actual = _choose(stream, history, first)
    assert (actual is first) == (which != "plain")
    assert (stream.position is not None) == (which == "plain")


@pytest.mark.parametrize("choices", (None, [], [None], [Box(message=None)], (), {}))
def test_incomplete_response_shape_prevents_later_adoption(choices):
    stream = cart_stream.CartStream([], **_ARGS)
    history = _step(stream)
    stream.inspect_choices(Box(choices=choices))
    draft = _plain(task.study._batch(_NAME, False, False))
    assert _choose(stream, history, draft) is draft and not stream.active


def test_overlay_is_additive_and_in_the_expected_order(monkeypatch):
    source = (
        overlay._BEFORE
        + "        fixture()\n"
        + overlay._MERGE
        + overlay._APPEND
        + "            messages.append(...)\n"
    )
    monkeypatch.setattr(overlay.log_feedback, "verified", lambda _: {overlay._FILE: source.encode()})
    assert overlay.checked(None, enabled=False) == source
    revised = overlay.checked(None, enabled=True)
    assert (
        revised
        == overlay._OPEN
        + overlay._BEFORE
        + "        fixture()\n"
        + overlay._INSPECT
        + overlay._MERGE
        + overlay._APPEND
        + overlay._CHOOSE
        + "            messages.append(...)\n"
    )
    delta = overlay.diff(None)
    assert all(not s.startswith("-") for s in delta.splitlines()[2:])
    assert delta.count("cart_selector.") == 2
    with pytest.raises(ValueError):
        overlay._edit(revised)


@pytest.mark.parametrize("part", (overlay._BEFORE, overlay._MERGE, overlay._APPEND))
@pytest.mark.parametrize("damage", ("duplicate", "absent"))
def test_refuse_drift_or_second_application(part, damage):
    source = overlay._BEFORE + overlay._MERGE + overlay._APPEND
    with pytest.raises(ValueError):
        overlay._edit(source.replace(part, part * 2 if damage == "duplicate" else ""))


@pytest.mark.parametrize("damage", ("prior", "exception"))
def test_no_overwrite_or_raw_exception(tmp_path, monkeypatch, capsys, damage):
    def forbidden(*args, **kwargs):
        assert damage == "exception" and kwargs == {"resume": False, "cache_source": None}
        raise ValueError("private-source")

    monkeypatch.setattr(task, "reproduce", forbidden)
    dest = tmp_path / "out"
    if damage == "prior":
        dest.write_bytes(b"old")
    with pytest.raises(SystemExit) as stop:
        task.main(["--source", "x", "--logs-source", "y", "--jq", "z", "--out", str(dest)])
    assert stop.value.code == 2
    assert "private-source" not in capsys.readouterr().err
    if damage == "prior":
        assert dest.read_bytes() == b"old"
    else:
        assert not dest.exists()
