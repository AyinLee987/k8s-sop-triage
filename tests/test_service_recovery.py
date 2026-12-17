"""Use the actual opt-in field observer with visible, synthetic Service replies."""

from copy import deepcopy

import pytest
import service_receipt_replay as lab
from test_cart_stream import _ARGS, _plain
from test_decision_correction import _feed
from test_decision_observer import _inspect

from triage import decision_correction

_NAME = "cartservice"


def _adopt(mode="aligned", reverse=True, *, fixture=None):
    data = lab.cases._history(_NAME, fixture or lab.lab._fixture(_NAME, mode), reverse)
    guard = decision_correction.FieldCorrection([], policy="fields", **_ARGS)
    assert not _feed(guard, [], data[0])[0]
    assert guard.service_check(data[:3], compacted=False) is None
    changed, wire = _feed(guard, data[:3], lab.lab._inputs(_NAME, False)[1])
    assert changed and wire == data[3]
    return guard, data


def _read(guard, data):
    before = deepcopy((vars(guard), data))
    note = guard.service_check(data, compacted=False)
    assert (vars(guard), data) == before and guard.adopted["receipt"] == "awaiting"
    for secret in (
        "192.0",
        "metadata",
        "ports[",
        "addresses",
        "private",
        "tool_call_id",
        "707",
        "jq_expr",
        "synthetic error",
    ):
        assert secret not in repr(note)
    return note


@pytest.mark.parametrize("mode", lab.lab._MODES)
@pytest.mark.parametrize("reverse", [False, True])
def test_repair_trigger_is_never_a_configuration_citation(mode, reverse):
    guard, data = _adopt(mode, reverse)
    note = _read(guard, data)
    assert note["state"] == ("ready_ports_match" if mode == "aligned" else lab.lab._expected(mode, True))
    assert note["basis"] == ([1] if mode in ("selector", "service_target") else [1, 3])
    assert note["service"] == _NAME and note["through_turn"] == 2
    assert note["trigger"] == 2 and note["checked"] == 3 and note["receipt"] == "nonempty"
    note["basis"].append(99)
    assert 99 not in _read(guard, data)["basis"]
    _feed(guard, data, {"role": "assistant", "content": "done"})
    assert not guard.active and guard.adopted["receipt"] == "nonempty"
    assert guard.service_check(data, compacted=False) is None


@pytest.mark.parametrize("damage", lab._DAMAGE)
@pytest.mark.parametrize("mode", ["aligned", "slice_port", "selector", "service_target"])
def test_a_bad_recheck_cannot_back_a_port_claim_or_remove_a_service_observation(damage, mode):
    guard, data = _adopt(mode)
    lab._alter(data, damage)
    note = _read(guard, data)
    assert note["receipt"] == lab._DAMAGE[damage]
    if mode in ("selector", "service_target"):
        assert note["basis"] == [1] and note["state"] == lab.lab._expected(mode, True)
    else:
        assert note["state"] == "review"
        assert note["basis"] == ([1, 3] if damage == "missing_name" else [])
    _feed(guard, data, {"role": "assistant", "content": "done"})
    assert guard.adopted["receipt"] == note["receipt"]


@pytest.mark.parametrize(
    "damage",
    ["pending", "history", "approval", "id", "incomplete", "duplicate", "turn", "compressed", "unknown"],
)
def test_after_choice_or_on_discontinuity_remove_the_entire_display(damage):
    guard, data = _adopt()
    if damage == "pending":
        _inspect(guard, _plain(data[3]))
    elif damage == "history":
        data[0]["tool_calls"][0]["function"]["arguments"] += " "
    elif damage == "approval":
        data[-1]["pending_approval"] = True
    elif damage == "id":
        data[-1]["tool_call_id"] = "address"
    elif damage == "incomplete":
        data.pop()
    elif damage == "duplicate":
        data.append(deepcopy(data[-1]))
    elif damage == "turn":
        guard.observed += 1
    compacted = None if damage == "unknown" else damage == "compressed"
    assert guard.service_check(data, compacted=compacted) is None


@pytest.mark.parametrize("gap", lab.cases._GAPS)
def test_summary_shows_partial_coverage_without_generalizing_to_every_member(gap):
    fixture = lab.cases._fixture(_NAME, gap, "aligned", True)
    note = _read(*_adopt(fixture=fixture))
    assert note["state"] == "review" and note["basis"] == [1, 3]
    assert note["ready_ports"] == {"members": 2, "matched": 1, "different": 0, "unresolved": 1}


def test_another_service_cannot_be_the_missing_current_mapping():
    guard, data = _adopt()
    other = lab.cases._history("frontend", lab.lab._fixture("frontend", "aligned"), True)
    data[0]["tool_calls"][0] = other[0]["tool_calls"][0]
    data[2] = other[2]
    assert _read(guard, data) is None
    fresh = decision_correction.FieldCorrection([], policy="fields", **_ARGS)
    _feed(fresh, [], data[0])
    assert _feed(fresh, data[:3], lab.lab._inputs(_NAME, False)[1])[0]
    note = _read(fresh, data)
    assert note["state"] == "review" and note["basis"] == [] and "ready_ports" not in note


@pytest.mark.parametrize("fault", ["broad", "other", "selector", "filter", "unknown"])
def test_trigger_requires_one_boutique_service_without_an_extra_predicate(fault):
    import json

    from triage import service_recovery

    call = deepcopy(lab.lab._inputs(_NAME, False)[1]["tool_calls"][0])
    args = json.loads(call["function"]["arguments"])
    if fault == "broad":
        args["label_selector"] = None
    elif fault == "other":
        args["namespace"] = "other"
    elif fault == "selector":
        args["field_selector"] = "metadata.name=part"
    elif fault == "filter":
        args["jq_expr"] = args["jq_expr"].replace("|", '|select(.metadata.name=="part")|', 1)
    elif fault == "unknown":
        args["label_selector"] = "kubernetes.io/service-name=not-on-list"
    call["function"]["arguments"] = json.dumps(args)
    assert service_recovery._target(call, {"issued": 3, "turn": 2}) is None


@pytest.mark.parametrize("stage", ["prior", "same", "later", "duplicate"])
def test_reuse_is_limited_to_one_immediately_preceding_service_read(stage):
    from triage import service_recovery

    turns = {"prior": [1], "same": [3], "later": [4], "duplicate": [2, 2]}[stage]
    state = {
        "evidence": {
            "service": [{"turn": t, "issued": i} for i, t in enumerate(turns, 1)],
            "slice": [{"issued": 5}],
        }
    }
    assert service_recovery._observed(state, 3, 5) == (None, True)
    state["evidence"]["service"] = [{"turn": 2, "issued": 3}]
    state["evidence"]["slice"].append({"issued": 6})
    assert service_recovery._observed(state, 3, 5) == (3, False)


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("flip", [True, False])
@pytest.mark.parametrize("more", ["none", "missing", "other_query", "unready"])
def test_only_one_visible_page_can_supply_both_sides_of_a_mixed_result(reverse, flip, more):
    fixture = lab.cases._fixture(_NAME, "mixed", "aligned", flip)
    rows = fixture["endpointslices"][0]
    if more == "missing":
        extra = deepcopy(rows[0])
        extra["metadata"]["name"] += "-missing"
        extra["endpoints"][0]["addresses"] = ["192.0.2.3"]
        extra["ports"] = []
        rows.append(extra)
    if more == "unready":
        for row in rows:
            if row["ports"][0]["port"] == 7071:
                row["endpoints"][0]["conditions"]["ready"] = False
    if more == "other_query":
        fixture["services"][0][0]["spec"]["ports"][0]["targetPort"] = 9999
    guard, data = _adopt(fixture=fixture, reverse=reverse)
    note = _read(guard, data)
    if more == "other_query":
        assert note["state"] == "review" and "ready_ports" not in note and not note["basis"]
    elif more == "unready":
        assert note["state"] == "ready_ports_match" and note["ready_ports"]["members"] == 1
    else:
        assert note["state"] == "review" and note["basis"] == [1, 3]
        assert note["ready_ports"] == {
            "members": 2 + int(more == "missing"),
            "matched": 1,
            "different": 1,
            "unresolved": int(more == "missing"),
        }
        assert note["reason"] == "mixed_ready_ports"
