"""Keep the original request inventory but limit comparison to the triggering pair of batches."""

import json
from copy import deepcopy

import pytest
import service_label_window_replay as window
from test_cart_stream import _ARGS
from test_decision_correction import _feed

from triage import service_label_stream

trial = window.trial
sim = window.sim
_NAME = "frontend-external"


def test_old_requests_reserve_a_projection_even_if_the_observation_window_moved():
    assert window.collect()["counts"] == {"collisions": 96, "separate_window": 24}


def _old_service():
    source = trial.lab._inputs(_NAME, False)[0]
    call = source["tool_calls"][0]
    source["tool_calls"] = [call]
    call["id"] = "old"
    fixture = trial.lab._fixture(_NAME, "service_target")
    return [source, sim.actions.task.cases._reply(call, fixture)]


def _run(previous, mode="aligned", reverse=False):
    if previous == "service":
        older = _old_service()
    elif previous == "none":
        older = []
    else:
        older = window._past(_NAME, trial._fixed(_NAME, "follow", False)["jq_expr"], True)
    current, slices = window._pending(_NAME, mode)
    if reverse:
        current[1], current[2] = current[2], current[1]
    actor = service_label_stream.ServiceLabelStream([], enabled=True, **_ARGS)
    if older:
        assert _feed(actor, [], older[0]) == (False, older[0])
    assert _feed(actor, older, current[0]) == (False, current[0])
    pending = [*older, *current[:-1]]
    assert actor.service_check(pending, compacted=False) is None
    changed, selected = _feed(actor, pending, current[-1])
    assert changed
    h, _ = sim._history([*pending, selected], slices)
    return actor, h


@pytest.mark.parametrize("previous", ["service", "slice", "none"])
@pytest.mark.parametrize("mode", ["aligned", "mixed", "gap_match", "unknown_ready", "slice_port"])
@pytest.mark.parametrize("reverse", [True, False])
def test_current_evidence_has_a_stable_window_and_absolute_citations(previous, mode, reverse):
    actor, h = _run(previous, mode, reverse)
    old = deepcopy(h)
    note = actor.service_check(h, compacted=False)
    offset = int(previous != "none")
    assert note["kind"] == "service_label" and note["service"] == _NAME
    assert note["through_turn"] == 2 + offset and note["since_turn"] == 1 + offset
    assert note["basis"] == [1 + offset, 3 + offset] and note["trigger"] == 2 + offset
    assert note["checked"] == 3 + offset and note["receipt"] == "nonempty"
    assert note["state"] == {"aligned": "ready_ports_match", "slice_port": "slice_port_difference"}.get(
        mode, "review"
    )
    assert (note.get("reason") == "mixed_ready_ports") == (mode == "mixed")
    assert "192.0.2" not in json.dumps(note) and "metadata" not in json.dumps(note)
    assert old == h
    assert not _feed(actor, h, {"role": "assistant", "content": "done"})[0]
    assert actor.service_check(h, compacted=False) is None


@pytest.mark.parametrize("damage", sim._DAMAGE)
def test_active_scope_requires_an_independent_verified_reply(damage):
    actor, h = _run("slice")
    old, slices = window._pending(_NAME)
    unedited, _ = sim._history(old, slices)
    damaged = sim._damage(h, unedited, damage)
    note = actor.service_check(damaged, compacted=False)
    assert note["state"] == "review" and note["basis"] == [] and "ready_ports" not in note


def test_no_check_after_a_later_turn_or_changed_prefix():
    actor, h = _run("slice")
    assert actor.service_check(h[:-1], compacted=False) is None
    assert actor.service_check(h, compacted=True) is None
    copy = deepcopy(h)
    copy[1]["content"] += " "
    assert actor.service_check(copy, compacted=False) is None
    later = trial._batch(_NAME, "follow", False)
    later["tool_calls"][0]["id"] = "another"
    assert _feed(actor, h, later) == (False, later)
    history, _ = sim._history([*h, later], trial.lab._fixture(_NAME, "slice_port")["endpointslices"][0])
    assert actor.service_check(history, compacted=False) is None


def test_equivalent_whitespace_and_omitted_null_keys_reserve_a_projection_but_other_scope_does_not():
    current, _ = window._pending(_NAME)
    for prior_name, expected in ((_NAME, "held"), ("frontend", "ready")):
        past = window._past(prior_name, trial._LABELED, True)
        fn = past[0]["tool_calls"][0]["function"]
        old = fn["arguments"]
        encoded = trial._LABELED.replace("service-name", "service-\\u006eame").replace(" | ", " |")
        sim.actions._expr(past[0], 0, encoded)
        assert old in past[1]["content"]
        past[1]["content"] = past[1]["content"].replace(old, fn["arguments"], 1)
        assert window.service_label_draft.prepare([*past, *current]).state == expected
