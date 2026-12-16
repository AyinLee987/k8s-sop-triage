"""A stop is an observable decision, not evidence about why the agent stopped."""

import json
from copy import deepcopy

import pytest
import test_reflection_cli as external
from test_reflect_trials import record, window

from boutique import reflect as rf

lab = external.lab
NEUTRAL = "agent 本轮没有申请操作。用户侧尚未达到恢复标准。"
LEGACY = "agent 认为现有操作修不了，不再申请操作；用户侧没有恢复。"
WAIT = "先等待已保留的调整生效，再观察下一批请求。"


def stopped(monkeypatch, *, per_action=False):
    """A partial improvement followed by a valid decision to request no more actions."""
    data = record(
        monkeypatch,
        window(80),
        window(10),
        targets=("frontend",),
        outcome="agent_stopped",
        per_action=per_action,
    )
    data["rounds"].append(
        {
            "round": 2,
            "answer": "观察中",
            "plan": {"actions": [], "explanation": WAIT},
            "actions": [],
            "observation": None,
        }
    )
    return data


@pytest.mark.parametrize("per_action", [True, False])
def test_wait_after_a_kept_partial_improvement_is_not_an_admission_of_failure(monkeypatch, per_action):
    data = stopped(monkeypatch, per_action=per_action)
    before = deepcopy(data)
    assert data["rounds"][0]["kept"] is True
    material = rf.material(data, "页面变慢", "C")
    assert data == before and material.endswith(NEUTRAL) and LEGACY not in material
    assert WAIT in material and "已保留" in material
    first = rf.material(data, "页面变慢", "B")
    assert WAIT not in first and NEUTRAL not in first and LEGACY not in first


def test_last_active_round_distinguishes_exhaustion_from_a_claimed_stop(monkeypatch):
    data = stopped(monkeypatch)
    data["rounds"].pop()
    with pytest.raises(ValueError):
        rf.material(data, "页面变慢", "C")
    data["outcome"] = "rounds_exhausted"
    text = rf.material(data, "页面变慢", "C")
    assert "轮数用完" in text and NEUTRAL not in text


@pytest.mark.parametrize(
    "damage",
    ["missing_actions", "missing_execution", "false_keep", "none", "exhausted", "intermediate", "false_stop"],
)
def test_only_a_terminal_explicit_empty_list_can_record_a_verified_stop(monkeypatch, damage):
    data = stopped(monkeypatch)
    first, last = data["rounds"]
    if damage == "missing_actions":
        del last["plan"]["actions"]
    elif damage == "missing_execution":
        del last["actions"]
    elif damage == "false_keep":
        last["kept"] = True
    elif damage == "none":
        last["plan"]["actions"] = None
    elif damage == "exhausted":
        data["outcome"] = "rounds_exhausted"
    elif damage == "intermediate":
        # The rest of the trace would remain valid if this round were silently ignored.
        data["rounds"].insert(0, {**deepcopy(last), "round": 1})
        first["round"], last["round"] = 2, 3
    else:
        last["plan"]["actions"] = deepcopy(first["plan"]["actions"])
    with pytest.raises(ValueError):
        rf.material(data, "页面变慢", "C")


@pytest.mark.parametrize(
    "field", ["observation", "observation_first", "effective_observation", "after_rollback"]
)
def test_no_action_round_cannot_claim_a_new_measurement(monkeypatch, field):
    data = stopped(monkeypatch)
    data["rounds"][-1][field] = window(0)
    with pytest.raises(ValueError):
        rf.material(data, "页面变慢", "C")


def _prompts(path):
    system = rf.COMMON + rf.VERIFIED + rf.OUTPUT
    text = path.read_text(encoding="utf8")
    assert text.startswith(system + "\n\n") and text.endswith(NEUTRAL + "\n")
    user = text.removeprefix(system + "\n\n").removesuffix("\n")
    return system, user, user.removesuffix(NEUTRAL) + LEGACY


def _commit(lab):
    lab.run(mode="C")
    system, current, old = _prompts(lab.prompt)
    lab.reply.write_text(external.REPLY, encoding="utf8")
    lab.run(mode="C")
    (entry,) = json.loads(lab.log.read_bytes())
    assert entry["material_revision"] == "outcome-v2"
    assert entry["prompt_sha256"] == rf.sop_library.digest([system, current])
    return entry, rf.sop_library.digest([system, old])


def test_legacy_hash_is_for_committed_entries_only_and_new_prompts_stay_neutral(lab):
    # A literal quotation inside the agent's answer must never be rewritten as part of the tail.
    source = lab.root / "runs/demo.json"
    data = external.incident("demo")
    data["rounds"][0]["answer"] = "先前的记录写道 " + NEUTRAL
    source.write_text(json.dumps(data), encoding="utf8")
    entry, old_hash = _commit(lab)
    del entry["material_revision"]
    entry["prompt_sha256"] = old_hash
    lab.log.write_text(json.dumps([entry]), encoding="utf8")
    before = lab.log.read_bytes()
    lab.run(mode="C", ids="demo,second")
    assert lab.log.read_bytes() == before
    system, user, _ = _prompts(lab.prompt.with_name("second.prompt.md"))
    assert LEGACY not in user and external.ADD["text"] in user
    lab.reply.with_name("second.response.json").write_text('{"changes":[]}', encoding="utf8")
    lab.run(mode="C", ids="demo,second")
    first, second = json.loads(lab.log.read_bytes())
    assert first == entry and second["material_revision"] == "outcome-v2"
    assert second["prompt_sha256"] == rf.sop_library.digest([system, user])
    saved = external.tree(lab.root)
    lab.run(mode="C", ids="demo,second")
    assert external.tree(lab.root) == saved


@pytest.mark.parametrize("damage", ["marked_old", "unmarked_new", "unmarked_changed", "unknown_revision"])
def test_resume_uses_one_exact_hash_for_the_recorded_revision(lab, damage):
    entry, old_hash = _commit(lab)
    if damage == "marked_old":
        entry["prompt_sha256"] = old_hash
    elif damage == "unknown_revision":
        entry["material_revision"] = "unknown"
    else:
        del entry["material_revision"]
        if damage == "unmarked_changed":
            entry["prompt_sha256"] = old_hash
            record = external.incident("demo")
            record["rounds"][0]["answer"] = "后来修改的分析"
            (lab.root / "runs/demo.json").write_text(json.dumps(record), encoding="utf8")
    lab.log.write_text(json.dumps([entry]), encoding="utf8")
    saved = external.tree(lab.root)
    with pytest.raises(SystemExit):
        lab.run(mode="C", ids="demo,second")
    assert external.tree(lab.root) == saved


def test_uncommitted_external_reply_to_old_prompt_cannot_be_consumed(lab):
    lab.run(mode="C")
    system, _, old = _prompts(lab.prompt)
    lab.prompt.write_text(system + "\n\n" + old + "\n", encoding="utf8")
    lab.reply.write_text(external.REPLY, encoding="utf8")
    saved = external.tree(lab.root)
    with pytest.raises(SystemExit, match="prompt differs"):
        lab.run(mode="C")
    assert external.tree(lab.root) == saved and not lab.output.exists() and not lab.log.exists()


@pytest.mark.parametrize("cap", [1, 3, 0, -1, 1.0, None, True])
def test_stopping_on_the_final_round_differs_from_exhausting_the_budget(monkeypatch, cap):
    data = stopped(monkeypatch)
    for rnd in data["rounds"]:
        rnd.update(plan_error="", answer=json.dumps(rnd["plan"], ensure_ascii=False))
    for limit in (2, 3):
        data["max_rounds"] = limit
        assert rf.material(data, "页面变慢", "C").endswith(NEUTRAL)
    if cap != 3:
        data["max_rounds"] = cap
        with pytest.raises(ValueError):
            rf.material(data, "页面变慢", "C")
    data["rounds"].pop()
    data.update(outcome="rounds_exhausted", max_rounds=cap)
    if type(cap) is int and cap == 1:
        assert "轮数用完" in rf.material(data, "页面变慢", "C")
    else:
        with pytest.raises(ValueError):
            rf.material(data, "页面变慢", "C")


@pytest.mark.parametrize("extra", [{"namespace": "unrelated"}, {"error": "broken"}, {"tool_calls": [{}]}])
def test_plan_rejected_by_the_loop_is_not_a_valid_stop(monkeypatch, extra):
    data = stopped(monkeypatch)
    data["rounds"][-1]["plan"].update(extra)
    with pytest.raises(ValueError):
        rf.material(data, "页面变慢", "C")


def test_pre_revision_entries_can_only_precede_revisioned_entries(lab):
    _commit(lab)
    lab.run(mode="C", ids="demo,second")
    (lab.prompt.parent / "second.response.json").write_text(external.REPLY, encoding="utf8")
    lab.run(mode="C", ids="demo,second")
    first, second = json.loads(lab.log.read_bytes())
    del second["material_revision"]
    lab.log.write_text(json.dumps([first, second]), encoding="utf8")
    saved = external.tree(lab.root)
    with pytest.raises(SystemExit, match="material revision"):
        lab.run(mode="C")
    assert external.tree(lab.root) == saved
