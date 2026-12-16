"""Synthetic action receipts from the in-memory loop, replayed after JSON serialization."""

import json

import pytest
from test_reflect_trials import record, window

from scripts import holmes_loop as loop
from triage import remediate, repair_evidence


def run(monkeypatch, targets=("frontend",), *, each=False, failed=None, slow=30):
    data = record(
        monkeypatch,
        window(80),
        window(slow),
        targets=targets,
        per_action=each,
        failed=failed,
        outcome="rounds_exhausted" if slow else "resolved",
    )
    # Separate proposal, receipt and summary copies as they would be on disk.
    return json.loads(json.dumps(data["rounds"][0]))


def replay(rnd, *, each=False):
    return repair_evidence.verified_round(rnd, rnd["before"], "per_action" if each else "batch")


def rejected(*proposals):
    rnd = {"round": 1, "plan": {"actions": list(proposals)}, "observation": None}
    loop.verify_actions(None, list(proposals), window(80), rnd)
    assert rnd["decision"] == "all_rejected" and not rnd["trials"]
    return rnd


def test_malformed_proposals_can_be_rejected_without_any_trial():
    rnd = rejected(None, "not a command", {"op": "unknown"}, {"op": "scale", "replicas": True})
    lines, current = replay(rnd)
    assert current == rnd["before"] and "已保留" not in "".join(lines)


def test_a_null_command_must_still_be_present_on_its_rejection_row():
    rnd = rejected(None)
    # A null proposal still requires an explicit copy on its rejection row.
    del rnd["actions"][0]["action"]
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize("each", [False, True])
def test_the_cap_counts_proposals_including_rejections(monkeypatch, each):
    slots = remediate.MAX_ACTIONS
    rnd = run(monkeypatch, ("invalid",) * (slots - 1) + ("frontend", "cartservice"), each=each)
    assert rnd["action_numbers"] == [slots] and not rnd["actions"][-1]["accepted"]
    assert replay(rnd, each=each)[1] == window(30)
    # Add one more legitimate rejection before the only attempt.
    for rows in (rnd["plan"]["actions"], rnd["actions"]):
        rows.pop()
        rows.insert(0, rows[0])
    rnd["action_numbers"] = rnd["trials"][0]["action_numbers"] = [slots + 1]
    with pytest.raises(ValueError):
        replay(rnd, each=each)


@pytest.mark.parametrize(
    "proposal",
    [
        None,
        {"op": "unknown", "deployment": "frontend"},
        {"op": "scale", "deployment": "frontend", "replicas": True},
        {"op": "restart", "deployment": "frontend", "namespace": "other"},
        {"op": "restart", "deployment": "frontend", "service": "cartservice"},
    ],
)
def test_agreeing_copies_cannot_authorize_an_impossible_command(monkeypatch, proposal):
    rnd = run(monkeypatch)
    rnd["plan"]["actions"][0] = rnd["actions"][0]["action"] = proposal
    with pytest.raises(ValueError):
        replay(rnd)


def test_proposal_and_receipt_need_type_sensitive_identity(monkeypatch):
    rnd = run(monkeypatch)
    # Both commands are valid. Their extra annotations differ only in JSON type.
    rnd["actions"][0]["action"].update(namespace=remediate.NS, note=[{"v": 1}])
    rnd["plan"]["actions"][0].update(namespace=remediate.NS, note=[{"v": 1}])
    assert replay(rnd)[1] == window(30)
    rnd["plan"]["actions"][0]["note"][0]["v"] = True
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize("key", ["accepted", "ok", "result"])
def test_attempt_requires_complete_receipt(monkeypatch, key):
    rnd = run(monkeypatch)
    del rnd["actions"][0][key]
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize(
    ("key", "value"),
    [("accepted", 1), ("ok", 1), ("result", "未执行"), ("result", "拒绝：未知操作")],
)
def test_no_credit_for_a_contradictory_receipt(monkeypatch, key, value):
    rnd = run(monkeypatch)
    rnd["actions"][0][key] = value
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize("field", ["action_numbers", "kept"])
def test_trial_and_mirror_both_require_their_own_fields(monkeypatch, field):
    for part in ("trial", "round"):
        rnd = run(monkeypatch)
        target = rnd["trials"][0] if part == "trial" else rnd
        del target[field]
        with pytest.raises(ValueError):
            replay(rnd)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(("key", "alias"), [("action_numbers", [True]), ("kept", 1)])
def test_single_trial_mirror_disallows_boolean_integer_aliases(monkeypatch, legacy, key, alias):
    rnd = run(monkeypatch)
    if legacy:
        for row in (rnd, rnd["trials"][0]):
            for field in ("before", "observation", "effective_observation"):
                for marker in (
                    "observation_revision",
                    "summary_revision",
                    "seconds_basis",
                ):
                    del row[field][marker]
    assert replay(rnd)[1] == rnd["observation"]
    rnd[key] = alias
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize("each", [False, True])
def test_failed_rollout_allows_skipped_tail_only_after_last_attempt(monkeypatch, each):
    rnd = run(monkeypatch, ("frontend", "cartservice"), failed="frontend", each=each, slow=80)
    assert rnd["actions"][1]["result"] == "未执行" and rnd["kept"] is False
    assert replay(rnd, each=each)[1] == rnd["before"]
    for rows in (rnd["plan"]["actions"], rnd["actions"]):
        rows.reverse()
    rnd["action_numbers"] = rnd["trials"][0]["action_numbers"] = [2]
    with pytest.raises(ValueError):
        replay(rnd, each=each)


def test_verified_recovery_can_skip_later_valid_actions_only_in_per_action_mode(
    monkeypatch,
):
    rnd = run(monkeypatch, ("frontend", "invalid", "cartservice"), each=True, slow=0)
    assert rnd["actions"][1]["result"].startswith("拒绝：")
    assert rnd["actions"][2]["result"] == "未执行"
    assert replay(rnd, each=True)[1]["resolved"]
    with pytest.raises(ValueError):
        replay(rnd, each=False)


def test_an_invalid_command_cannot_be_a_pending_tail(monkeypatch):
    rnd = run(monkeypatch, ("frontend", "invalid"), each=True, slow=0)
    assert replay(rnd, each=True)[1]["resolved"]
    rnd["actions"][1]["result"] = "未执行"
    with pytest.raises(ValueError):
        replay(rnd, each=True)


@pytest.mark.parametrize("result", ["未执行", "拒绝：错误"])
def test_a_partial_improvement_cannot_hide_the_next_allowed_action(monkeypatch, result):
    rnd = run(monkeypatch, each=True)
    proposal = {"op": "restart", "deployment": "cartservice"}
    rnd["plan"]["actions"].append(proposal)
    rnd["actions"].append({"action": proposal, "accepted": False, "result": result})
    with pytest.raises(ValueError):
        replay(rnd, each=True)


@pytest.mark.parametrize("extra", [{"undone": []}, {"after_rollback": None}])
def test_a_kept_action_cannot_also_have_a_rollback(monkeypatch, extra):
    rnd = run(monkeypatch)
    rnd.update(extra)
    rnd["trials"][0].update(extra)
    with pytest.raises(ValueError):
        replay(rnd)


def test_configuration_unchanged_requires_an_explicit_null_observation(monkeypatch):
    rnd = run(monkeypatch)
    for copy in (rnd, rnd["trials"][0]):
        copy.update(decision="unchanged", kept=None, observation=None, effective_observation=rnd["before"])
    assert replay(rnd)[1] == rnd["before"]
    for copy in (rnd, rnd["trials"][0]):
        del copy["observation"]
    with pytest.raises(ValueError):
        replay(rnd)


def test_restarts_always_reach_measurement_even_if_configuration_is_unchanged(monkeypatch):
    rnd = run(monkeypatch)
    proposal = {"op": "restart", "deployment": "frontend"}
    rnd["plan"]["actions"][0] = rnd["actions"][0]["action"] = proposal
    assert replay(rnd)[1] == window(30)
    for copy in (rnd, rnd["trials"][0]):
        copy.update(decision="unchanged", kept=None, observation=None, effective_observation=rnd["before"])
    with pytest.raises(ValueError):
        replay(rnd)


@pytest.mark.parametrize(
    "hidden", [{"namespace": "outside"}, {"tool_calls": [{}]}, {"finish_reason": "length"}]
)
def test_global_plan_error_cannot_turn_into_an_individual_rejection(monkeypatch, hidden):
    rnd = run(monkeypatch)
    rnd["actions"].append({"action": hidden, "accepted": False, "result": "拒绝：不支持"})
    rnd["plan"]["actions"].append(hidden)
    with pytest.raises(ValueError):
        replay(rnd)
