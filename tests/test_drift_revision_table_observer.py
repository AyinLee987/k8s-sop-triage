"""Synthetic merged choices. Exercise the synchronous, read-only preview boundary."""

from copy import deepcopy

import pytest
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools
from test_drift_metadata_rows import _ROW, _origin, _page
from test_tool_localization_query import _raw

from triage.decision_drift_observer import DriftObserver


def _read(actor, rows, message, n=1, compacted=False):
    return actor.preview_revision_table(rows, message, issued=n, compacted=compacted)


def _ready(pattern=None):
    h = _raw([_origin(pattern=pattern)], [_page([_ROW])])["messages"]
    h[0]["token_count"] = 9
    actor = DriftObserver(h[:2], **_ARGS)
    m = _model(h[2])
    assert _read(actor, h[:2], m) is None
    _inspect(actor, m)
    assert _read(actor, h[:2], m) is None
    _choose(actor, h[:2], m, tools=_tools())
    return h, actor, m


@pytest.mark.parametrize("pattern", [None, "private"])
def test_preview_before_append_is_detached_and_scoped_to_the_inspected_choice(pattern):
    h, actor, m = _ready(pattern)
    before = deepcopy(h), m.model_dump()
    actor.current.clear()
    preview = _read(actor, h[:2], m)
    assert preview.summary() == {
        "state": "review_row_filter" if pattern else "confirm_revision_table",
        "issued": 1,
        "column": 3,
        "position": 1,
    }
    assert preview.replacement and "private" not in repr(preview)
    preview.replacement.clear()
    assert _read(actor, h[:2], m).replacement and "private" not in repr(vars(actor))
    assert (h, m.model_dump()) == before
    assert _read(actor, h[:3], m) is None and _read(actor, h[:4], m) is None
    assert actor.first_verified_after_replies(h[:4], compacted=False)
    assert _read(actor, h[:2], m) is None
    assert actor.first_verified_after_replies(h[:4], compacted=False)
    nxt = _model(h[4])
    _inspect(actor, nxt)
    _choose(actor, h[:4], nxt, tools=_tools())
    assert _read(actor, h[:2], m) is None
    assert _read(actor, h[:4], nxt, 1).state == "held"
    assert _read(actor, h[:4], nxt, 2).state == "unchanged"


def test_inspection_closes_the_old_preview_even_without_a_receipt_read():
    h, actor, m = _ready()
    assert _read(actor, h[:2], m).replacement
    _inspect(actor, _model(h[4]))
    actor.current = {}
    assert _read(actor, h[:2], m) is None


@pytest.mark.parametrize(
    "damage",
    ["id", "args", "history", "cache", "added_cache", "signature", "missing", "compacted", "index", "unseen"],
)
def test_failed_bindings_do_not_replace_or_suppress_the_original_message(damage):
    h, actor, m = _ready()
    past = deepcopy(h[:2])
    node = deepcopy(m)
    if damage == "id":
        node.tool_calls[0].id = "other"
    elif damage == "args":
        node.tool_calls[0].function.arguments += " "
    elif damage == "history":
        past[1]["content"] = "other"
    elif damage == "cache":
        past[0]["token_count"] = 7
    elif damage == "added_cache":
        past[1]["token_count"] = 9
    elif damage == "signature":
        node.tool_calls[0].function.signature = "private"
    elif damage == "missing":
        node = None
    elif damage == "unseen":
        actor.current = {"metadata_checks": [{"issued": 2}]}
        assert _read(actor, past, node, 2).state == "held"
    if damage != "unseen":
        assert _read(actor, past, node, True if damage == "index" else 1, damage == "compacted") is None
    assert actor.active and _read(actor, h[:2], m).replacement


def test_folded_selected_message_must_match_all_siblings():
    h = _raw([_page([_ROW]), _origin()])["messages"]
    actor = DriftObserver(h[:2], **_ARGS)
    merged = _model(h[2])
    parts = [_model({"role": "assistant", "tool_calls": [c]}) for c in h[2]["tool_calls"]]
    parts[0].content = h[2]["content"]
    _inspect(actor, *parts)
    _choose(actor, h[:2], merged, tools=_tools())
    assert _read(actor, h[:2], merged, 2).position == 2
    assert _read(actor, h[:2], merged, 1).state == "unchanged"
    merged.tool_calls[0].function.arguments += " "
    assert _read(actor, h[:2], merged, 2) is None
