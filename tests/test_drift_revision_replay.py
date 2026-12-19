"""Independent position and copy checks for the pinned revision replay."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_metadata_rows import _origin
from test_drift_revision_notes import _copy, _other
from test_drift_verified_prompt import _boundaries
from test_tool_localization_query import _raw

from scripts import cart_stream_dispatch as loop
from scripts import drift_metadata_first
from scripts import drift_prompt_replay as baseline
from scripts import drift_revision_replay as audit
from triage import decision_drift, drift_prompt, holmes_io


def _case(reverse=False):
    data = _raw([_origin()], [_time(), _other()])
    history = data["messages"]
    if reverse:
        history[-3:-1] = reversed(history[-3:-1])
        data["tool_calls"].reverse()
    plan = audit._plan(drift_metadata_first.audit(history, data["tool_calls"]))
    assert set(plan) == {3} and (plan[3]["prior_issued"], plan[3]["issued"]) == (1, 3)
    numbers = {
        call["id"]: i for i, call in enumerate((c for m in history for c in m.get("tool_calls") or []), 1)
    }
    expected = baseline._plan(decision_drift.locate(history, compacted=False), verified=True)
    drive = _boundaries(history)
    next(drive)
    o, h, old = next(drive)
    return h, old, _copy(o, h), numbers, plan[3], expected[3]


@pytest.mark.parametrize("reverse", [False, True])
def test_restore_exact_old_location_and_changed_reply_only(reverse):
    h, old, actual, numbers, page, expected = _case(reverse)
    before = deepcopy(actual)
    restored, n = audit._strip(h, actual, numbers, page)
    assert holmes_io._same_json(actual, before) and holmes_io._same_json(restored, old)
    assert 0 < n <= 1024
    [original] = baseline._verify_input(h, restored, numbers, expected)
    assert original["issued"] == 2 and original["added_bytes"] + n <= 1024


@pytest.mark.parametrize(
    "change",
    ["missing", "copied", "wrong_prior", "wrong_id", "counter", "changed_old", "late", "changed_prefix"],
)
def test_must_reject_moved_or_rewritten_suffix_and_preserve_old_locations(change):
    h, old, actual, numbers, page, expected = _case()
    target = next(i for i in (-2, -1) if numbers[h[i]["tool_call_id"]] == 3)
    peer = -3 - target
    text = actual[target]["content"][len(h[target]["content"]) :]
    assert drift_prompt._REVISION in text
    if change == "missing":
        actual = old
    elif change == "copied":
        actual[peer]["content"] += text
    elif change == "wrong_prior":
        actual[target]["content"] = actual[target]["content"].replace("#1", "#4")
    elif change == "wrong_id":
        actual[target]["tool_call_id"] = h[peer]["tool_call_id"]
    elif change == "counter":
        actual[target]["token_count"] = 1
    elif change == "changed_old":
        actual[peer]["content"] += "changed"
    elif change == "changed_prefix":
        actual[0]["content"] = "changed"
    else:
        page = None
    with pytest.raises(ValueError):
        restored, _ = audit._strip(h, actual, numbers, page)
        baseline._verify_input(h, restored, numbers, expected)


@pytest.mark.parametrize("flag,verified", [(1, True), ("yes", True), (True, False)])
def test_explicit_verified_replay_only(monkeypatch, flag, verified):
    monkeypatch.setattr(loop.overlay, "checked", lambda *a, **kw: "")
    with pytest.raises(ValueError):
        loop._compile(None, True, shadow=True, verified_prompt=verified, metadata_followup=flag)
