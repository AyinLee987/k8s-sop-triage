"""Validate repair evidence before a reflection model can learn from it."""

from __future__ import annotations

import json

from triage import remediate


def complete_fix(record: dict, sid: str) -> bool:
    """Accept either outcome of a complete independent engineer run, never a partial one."""
    if (
        not isinstance(record, dict)
        or record.get("scenario") != sid
        or any(key in record for key in ("reset_error", "restore_error", "error"))
        or not remediate.reliable_observation(record.get("before"))
        or record["before"]["resolved"]
        or not isinstance(record.get("steps"), list)
        or not record["steps"]
        or type(record.get("resolved")) is not bool
        or record.get("outcome") != ("resolved" if record["resolved"] else "not_resolved")
    ):
        return False
    initial = record["before"]
    for number, step in enumerate(record["steps"], 1):
        if (
            not isinstance(step, dict)
            or type(step.get("n")) is not int
            or step["n"] != number
            or not isinstance(step.get("operation"), str)
            or not step["operation"].strip()
            or type(step.get("improved")) is not bool
            or not remediate.reliable_observation(step.get("observation"))
            or step.get("rollout_failed")
        ):
            return False
        if any(
            initial.get(key) != step["observation"].get(key) for key in ("traffic_scope", "summary_revision")
        ):
            return False
    return record["steps"][-1]["observation"]["resolved"] is record["resolved"]


def _require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent repair evidence")


def _measurement(stats):
    if not remediate.reliable_observation(stats):
        return "本次观察无法核验，不能判断效果。"
    return remediate.describe(stats, checkout=True)


def _observations(step):
    lines = []
    repeated = "observation_first" in step
    if repeated:
        lines.append("首测　" + _measurement(step["observation_first"]))
    if step.get("observation") is not None:
        lines.append(("重测　" if repeated else "首测　") + _measurement(step["observation"]))
    return lines


def engineer_steps(fix):
    """Keep each observation next to the engineer's operation, including failed first polls."""
    lines = []
    for step in fix["steps"]:
        lines.append(f"{step['n']}. {step['operation']}")
        lines.extend("   " + text for text in _observations(step))
    return lines


def _trial(trial, commands, current, lines):
    decision = trial.get("decision")
    kept = trial.get("kept")
    after = trial.get("observation")
    rollback = trial.get("after_rollback")
    _require(
        trial.get("before") == current
        and not current["resolved"]
        and all(command.get("ok") is True for command in commands[:-1])
    )
    _require(commands[-1].get("ok") is (decision != "execution_failed"))
    lines.append("操作前　" + _measurement(current))
    if len(commands) > 1:
        lines.append("这组操作共用一次验证，无法单独判断各项效果。")
    if decision in ("unchanged", "execution_failed"):
        _require(after is None and "observation_first" not in trial)
    else:
        _require(isinstance(after, dict))
        lines.extend(_observations(trial))
    if decision == "unchanged":
        _require(kept is None and rollback is None)
        lines.append("配置未变，未得到可比较的干预结果。")
        effective = current
    elif decision == "kept":
        _require(kept is True and rollback is None and remediate.reliable_observation(after))
        lines.append("改动已保留。效果相对于本步操作前的状态。")
        effective = after
    else:
        _require(decision in ("execution_failed", "no_verified_improvement"))
        _require(kept is False and remediate.reliable_observation(rollback))
        reason = "执行失败" if decision == "execution_failed" else "未能确认改善"
        lines.append(f"{reason}，改动已撤销。")
        lines.append("撤销后　" + _measurement(rollback))
        effective = rollback
    _require(
        trial.get("effective_observation") == effective
        and all(current.get(key) == effective.get(key) for key in ("traffic_scope", "summary_revision"))
    )
    return effective


def verified_round(rnd, baseline, mode):
    """Read trial history in execution order. Never use a round total to assign an individual effect."""
    trials, actions = rnd.get("trials"), rnd.get("actions")
    proposals = (rnd.get("plan") or {}).get("actions")
    _require(
        isinstance(trials, list)
        and isinstance(actions, list)
        and actions
        and all(isinstance(row, dict) and type(row.get("accepted")) is bool for row in actions)
        and [row.get("action") for row in actions] == proposals
        and mode in ("per_action", "batch")
        and (mode == "per_action" or len(trials) <= 1)
        and remediate.reliable_observation(baseline)
        and rnd.get("before") == baseline
    )
    lines = []
    attempted = []
    for i, row in enumerate(actions, 1):
        if row["accepted"]:
            attempted.append(i)
            _require(type(row.get("ok")) is bool)
            state = "命令成功" if row["ok"] else "执行失败"
        else:
            _require("ok" not in row)
            state = "未执行" if row.get("result") == "未执行" else "已拒绝，未执行"
        # The explicit ok field survives a long command echo and a failed rollout.
        # Do not expose kubectl stdout, stderr, or the private rollback command list.
        lines.append(f"操作 #{i}　{state}　" + json.dumps(row["action"], ensure_ascii=False))
    current = baseline
    order = []
    for i, trial in enumerate(trials, 1):
        _require(isinstance(trial, dict))
        ids = trial.get("action_numbers")
        _require(
            isinstance(ids, list)
            and ids
            and (mode != "per_action" or len(ids) == 1)
            and all(type(n) is int and 1 <= n <= len(actions) for n in ids)
            and (trial.get("decision") != "execution_failed" or i == len(trials))
        )
        order.extend(ids)
        lines.append("验证操作 " + "、".join(f"#{n}" for n in ids))
        current = _trial(trial, [actions[n - 1] for n in ids], current, lines)
    _require(order == attempted and current == rnd.get("effective_observation"))
    if not trials:
        _require(
            rnd.get("decision") == "all_rejected"
            and rnd.get("observation") is None
            and rnd.get("kept") is None
            and all(row.get("result") != "未执行" for row in actions)
        )
        lines.append("本轮没有执行操作，不能判断修复效果。")
    elif len(trials) == 1:
        _require(all(rnd.get(key) == value for key, value in trials[0].items()))
    else:
        kept = {t.get("kept") for t in trials}
        _require(
            rnd.get("decision") == "per_action"
            and rnd.get("observation") == current
            and rnd.get("kept") is (kept.pop() if len(kept) == 1 else None)
        )
    return lines, current


def check_outcome(record, current):
    """An observed recovery is creditable only if it follows a retained intervention."""
    _require(
        not any(key in record for key in ("error", "restore_error", "reset_error"))
        and remediate.reliable_observation(current)
        and isinstance(record.get("rounds"), list)
    )
    outcome = record.get("outcome")
    rounds = record["rounds"]
    final = rounds[-1] if rounds else {}
    trials = final.get("trials") or []
    if current["resolved"]:
        if not rounds:
            _require(outcome == "resolved_without_verified_fix")
        elif trials and trials[-1].get("kept") is True:
            _require(outcome == "resolved")
        else:
            _require(
                outcome == "resolved_without_verified_fix"
                and trials
                and trials[-1].get("after_rollback") == current
            )
    else:
        _require(rounds and outcome in ("rounds_exhausted", "agent_stopped", "no_plan"))
        if outcome != "rounds_exhausted":
            _require(not trials and not final.get("actions"))
