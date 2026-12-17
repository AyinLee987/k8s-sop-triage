"""Observer controls fail closed on different issuance, counts, pause markers or history."""

from copy import deepcopy
from types import SimpleNamespace as Box

import pytest

from scripts import cart_stream_source as overlay
from scripts import dispatch_shadow_controls as task


def test_observer_is_a_separate_checked_program(monkeypatch):
    text = overlay._BEFORE + overlay._MERGE + overlay._APPEND
    monkeypatch.setattr(overlay.log_feedback, "verified", lambda _: {overlay._FILE: text.encode()})
    assert overlay.checked(None, enabled=False) == text
    observed = overlay.checked(None, enabled=True, shadow=True)
    assert "CartStream" not in observed and observed.count("_new_observer(") == 1
    assert observed.index("_new_observer") < observed.index(overlay._INSPECT) < observed.index(overlay._MERGE)
    assert observed.index(overlay._MERGE) < observed.index(overlay._CHOOSE)
    assert "_new_observer" not in overlay.diff(None)
    with pytest.raises(ValueError):
        overlay.checked(None, enabled=False, shadow=True)
    with pytest.raises(ValueError):
        overlay._edit(text + "_new_observer", shadow=True)


@pytest.mark.parametrize("damage", ("pending", "marker", "body", "ok"))
def test_only_approved_transient_annotations_may_follow_the_cached_body(damage):
    message = {"role": "assistant", "tool_calls": [{"id": "slice", "function": {"arguments": "{}"}}]}
    profile = task._Profile(None)
    message["token_count"] = task.cache._cost(message)
    call = message["tool_calls"][0]
    call.update(
        pending_approval=damage != "pending", approval_token="other" if damage == "marker" else "synthetic-only"
    )
    if damage == "body":
        call["function"]["arguments"] += " "
    before = deepcopy(message)
    if damage == "ok":
        stored = profile.visible(message)
        assert stored == {"role": "assistant", "tool_calls": [call]}
    else:
        with pytest.raises(ValueError):
            profile.visible(message)
    assert message == before


@pytest.mark.parametrize("damage", ("request", "end", "extra", "wrong", "absent", "ok"))
@pytest.mark.parametrize("pause", (False, True))
def test_match_the_unmodified_arm_including_intermediate_snapshots(monkeypatch, damage, pause):
    def exercise(programs, *args, profile, keep_original, split, answer):
        assert answer == "done"
        assert keep_original and split and args[-1] == ("approval" if pause else "held")
        active = programs[True]
        profile.emissions = 4 if pause else 5
        profile.issued = [["a"]]
        profile.history = ["b"]
        if active and damage != "absent":
            if damage == "request":
                profile.issued[0][0] = "c"
            if damage == "end":
                profile.history[0] = "c"
            event = task.dispatch_budget.Opportunity(
                "candidate", 2, 1 if damage == "wrong" else 2, "caller_ports"
            )
            expected = dict.fromkeys(task.dispatch_budget.POLICIES, event)
            profile.observer = Box(observed=2, candidates=1, position=None, first=expected, isolated=expected)
        return {"backend_calls": int(active and damage == "extra"), "changed": 0, "approvals": int(pause)}

    monkeypatch.setattr(task.loop, "_exercise", exercise)
    args = ({False: False, True: True}, None, None, None, None, "aligned", True, False, True, pause)
    if damage == "ok":
        assert task._pair(*args)["backend_calls"] == 0
    else:
        with pytest.raises(ValueError):
            task._pair(*args)


def test_cannot_cross_contaminate_two_runs():
    p = task._Profile(None)
    options = {
        "tool_decisions": None,
        "frontend_tool_results": None,
        "iteration_offset": 0,
        "tool_number_offset": 0,
    }
    assert p._capture([], **options) is p.observer
    with pytest.raises(ValueError):
        p._capture([], **options)


@pytest.mark.parametrize("pause", [True, False])
@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize(
    "change", ["turn", "terminal", "number", "candidate", "latest", "missing", "adopted", "ok"]
)
def test_count_a_final_decision_only_if_it_happened(pause, position, change):
    notes = [
        {"turn": 1, "requests": 1, "state": "tools", "candidate": {"state": "none"}},
        {
            "turn": 2,
            "requests": 2,
            "state": "tools",
            "candidate": {
                "state": "candidate",
                "kind": "caller_ports",
                "position": position,
                "sibling_notices": 0,
            },
        },
    ]
    if not pause:
        notes.append({"turn": 3, "requests": 0, "state": "answer", "candidate": None})
    actor = Box(observed=len(notes), position=None, latest=deepcopy(notes[-1]))
    ctx = Box(reviews=notes, observer=actor)
    if change == "turn":
        notes[0]["turn"] = True
    elif change == "terminal":
        notes[-1]["state"] = "tools" if not pause else "answer"
    elif change == "number":
        notes[0]["requests"] = True
    elif change == "candidate":
        notes[1]["candidate"]["position"] = 3 - position
    elif change == "latest":
        actor.latest = notes[0]
    elif change == "missing":
        notes.pop()
    elif change == "adopted":
        actor.position = position
    if change == "ok":
        counts = task._review_counts(ctx, pause, position)
        assert counts == {
            "decisions": len(notes),
            "observed_batches": 2,
            "answers": int(not pause),
            "caller_candidates": 1,
        }
    else:
        with pytest.raises(ValueError):
            task._review_counts(ctx, pause, position)
