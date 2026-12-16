"""Validate repair evidence before a reflection model can learn from it."""

from __future__ import annotations

import json

from triage import holmes_io, observation_stats, remediate


def _windows_match(baseline, row):
    """Check even discarded measurements. A failed read can still be an honest observation."""
    for field in ("before", "observation_first", "observation", "after_rollback", "effective_observation"):
        if field not in row:
            continue
        sample = row[field]
        if "observation_revision" not in baseline:
            # Do not reinterpret historical attempts or accept a new window as legacy.
            if isinstance(sample, dict) and "observation_revision" in sample:
                return False
            continue
        if sample is None and field == "observation":  # rejected, unchanged or failed command
            continue
        if not remediate.consistent_observation(sample) or any(
            sample.get(key) != baseline.get(key)
            for key in ("observation_revision", "traffic_scope", "summary_revision")
        ):
            return False
    return True


def _decision_matches(before, step, improved, *, engineer=False):
    """Replay the stopping rule and compare the retained measurement to the pre-action baseline."""
    if "observation_revision" not in before:
        return True
    after = step["observation"]
    first = step.get("observation_first", after)
    retry = not remediate.improved(before, first)
    # Unlike the agent loop, fix_records continues its prescribed steps after
    # recovery and accepts the first reliable poll in that case.
    if engineer and before["resolved"] and remediate.reliable_observation(first):
        retry = False
    return retry == ("observation_first" in step) and remediate.improved(before, after) is improved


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
    previous = initial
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
            or not _windows_match(previous, step)
            or observation_stats.page_unchecked(previous, step["observation"])
            or not _decision_matches(previous, step, step["improved"], engineer=True)
        ):
            return False
        if any(
            initial.get(key) != step["observation"].get(key) for key in ("traffic_scope", "summary_revision")
        ):
            return False
        previous = step["observation"]
    return previous["resolved"] is record["resolved"]


def _require(condition):
    if not condition:
        raise ValueError("incomplete or inconsistent repair evidence")


def _measurement(stats):
    if not remediate.reliable_observation(stats):
        return "本次观察无法核验，不能判断效果。"
    return remediate.describe(stats, checkout=True)


def _observations(step, before):
    lines = []
    repeated = "observation_first" in step
    if repeated:
        lines.append("首测　" + _measurement(step["observation_first"]))
        if reason := remediate.page_warning(before, step["observation_first"]):
            lines.append(reason)
    if step.get("observation") is not None:
        lines.append(("重测　" if repeated else "首测　") + _measurement(step["observation"]))
        if reason := remediate.page_warning(before, step["observation"]):
            lines.append(reason)
    return lines


def engineer_steps(fix):
    """Keep each observation next to the engineer's operation, including failed first polls."""
    lines = []
    previous = fix["before"]
    for step in fix["steps"]:
        lines.append(f"{step['n']}. {step['operation']}")
        lines.extend("   " + text for text in _observations(step, previous))
        previous = step["observation"]
    return lines


def _identical(a, b):
    """Mapping equality alone accepts True as 1 even inside nested JSON arrays."""
    try:
        return json.dumps(a, sort_keys=True, allow_nan=False) == json.dumps(b, sort_keys=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return False


def _trial(trial, commands, current, lines):
    decision = trial.get("decision")
    kept = trial.get("kept")
    after = trial.get("observation")
    rollback = trial.get("after_rollback")
    _require(
        "observation" in trial and "kept" in trial
        and _identical(trial.get("before"), current)
        and not current["resolved"]
        and _windows_match(current, trial)
        and all(command.get("ok") is True for command in commands[:-1])
    )
    _require(commands[-1].get("ok") is (decision != "execution_failed"))
    lines.append("操作前　" + _measurement(current))
    if len(commands) > 1:
        lines.append("这组操作共用一次验证，无法单独判断各项效果。")
    if decision in ("unchanged", "kept"):
        _require("after_rollback" not in trial and "undone" not in trial)
    if decision in ("unchanged", "execution_failed"):
        _require(after is None and "observation_first" not in trial)
    else:
        _require(isinstance(after, dict) and _decision_matches(current, trial, decision == "kept"))
        lines.extend(_observations(trial, current))
    if decision == "unchanged":
        _require(kept is None and rollback is None and all(c["action"]["op"] != "restart" for c in commands))
        lines.append("配置未变，未得到可比较的干预结果。")
        effective = current
    elif decision == "kept":
        _require(kept is True and rollback is None and remediate.reliable_observation(after))
        lines.append("改动已保留。效果相对于本步操作前的状态。")
        effective = after
    else:
        _require(decision in ("execution_failed", "no_verified_improvement"))
        _require(kept is False and remediate.reliable_observation(rollback))
        _require(not observation_stats.page_unchecked(current, rollback))
        reason = "执行失败" if decision == "execution_failed" else "未能确认改善"
        lines.append(f"{reason}，改动已撤销。")
        lines.append("撤销后　" + _measurement(rollback))
        effective = rollback
    _require(
        _identical(trial.get("effective_observation"), effective)
        and all(current.get(key) == effective.get(key) for key in ("traffic_scope", "summary_revision"))
    )
    return effective


def verified_round(rnd, baseline, mode):
    """Read trial history in execution order. Never use a round total to assign an individual effect."""
    trials, actions = rnd.get("trials"), rnd.get("actions")
    plan = rnd.get("plan")
    _require(
        isinstance(plan, dict)
        and not rnd.get("plan_error")
        and not holmes_io.outcome_problem(rnd)
        and not remediate.plan_problem(plan)
    )
    proposals = plan["actions"]
    _require(
        isinstance(trials, list)
        and isinstance(actions, list)
        and actions
        and all(isinstance(row, dict) and "action" in row and type(row.get("accepted")) is bool for row in actions)
        and _identical([row["action"] for row in actions], proposals)
        and mode in ("per_action", "batch")
        and (mode == "per_action" or len(trials) <= 1)
        and remediate.reliable_observation(baseline)
        and _identical(rnd.get("before"), baseline)
        and _windows_match(baseline, rnd)
    )
    lines = []
    attempted = []
    skipped = False
    for i, row in enumerate(actions, 1):
        rejected = remediate.action_rejection(i, row["action"])
        result = row.get("result")
        _require(isinstance(result, str) and result.strip())
        if row["accepted"]:
            _require(not rejected and not skipped and result.strip() != "未执行" and not result.lstrip().startswith("拒绝："))
            attempted.append(i)
            _require(type(row.get("ok")) is bool)
            state = "命令成功" if row["ok"] else "执行失败"
        else:
            _require("ok" not in row)
            if rejected:
                _require(result.startswith("拒绝："))
                state = "已拒绝，未执行"
            else:
                _require(result == "未执行")
                skipped = True
                state = "未执行"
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
    _require(order == attempted and _identical(current, rnd.get("effective_observation")))
    if skipped:
        # Only execution failure truncates a batch. A successful recovery
        # also stops the per-action loop before its next eligible command.
        _require(trials and (
            trials[-1]["decision"] == "execution_failed"
            or (mode == "per_action" and current["resolved"])
        ))
    if "observation_revision" in baseline:
        # Only a single-trial round mirrors trial-specific fields at the top level.
        for key in ("action_numbers", "observation_first", "after_rollback", "undone"):
            _require((key in rnd) == (len(trials) == 1 and key in trials[0]))
        _require("kept" in rnd and "observation" in rnd)
    if not trials:
        _require(
            rnd.get("decision") == "all_rejected"
            and rnd.get("observation") is None
            and rnd.get("kept") is None
            and all(row.get("result") != "未执行" for row in actions)
        )
        lines.append("本轮没有执行操作，不能判断修复效果。")
    elif len(trials) == 1:
        _require(all(key in rnd and _identical(rnd[key], value) for key, value in trials[0].items()))
    else:
        kept = {t.get("kept") for t in trials}
        _require(
            rnd.get("decision") == "per_action"
            and _identical(rnd.get("observation"), current)
            and rnd.get("kept") is (kept.pop() if len(kept) == 1 else None)
        )
    return lines, current


def _check_stop(rounds, outcome):
    """An empty action plan exits the loop before any verification or later round."""
    for i, rnd in enumerate(rounds, 1):
        _require(isinstance(rnd, dict))
        plan = rnd.get("plan")
        if outcome == "no_plan" and i == len(rounds):
            _require(
                "plan" in rnd and plan is None
                and isinstance(rnd.get("plan_error"), str) and rnd["plan_error"].strip()
            )
        else:
            _require(isinstance(plan, dict) and not rnd.get("plan_error") and not remediate.plan_problem(plan))
            stopping = i == len(rounds) and outcome == "agent_stopped"
            _require((plan["actions"] == []) == stopping)
            if not stopping:
                continue
        _require(
            rnd.get("actions") == []
            and "observation" in rnd and rnd["observation"] is None
            and not holmes_io.outcome_problem(rnd)
            and not rnd.keys() & {
                "before", "trials", "action_numbers", "decision", "kept", "observation_first",
                "after_rollback", "effective_observation", "undone",
            }
        )


def check_outcome(record, current):
    """An observed recovery is creditable only if it follows a retained intervention."""
    _require(
        not any(key in record for key in ("error", "restore_error", "reset_error"))
        and remediate.reliable_observation(current)
        and _windows_match(current, record)
        and isinstance(record.get("rounds"), list)
    )
    outcome = record.get("outcome")
    rounds = record["rounds"]
    if "verification" in record or "observation_revision" in current:
        if "max_rounds" in record:
            cap = record["max_rounds"]
            _require(type(cap) is int and cap > 0 and len(rounds) <= cap)
            if outcome == "rounds_exhausted":
                _require(len(rounds) == cap)
        _check_stop(rounds, outcome)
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
