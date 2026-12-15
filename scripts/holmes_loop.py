"""Fix-and-verify loop: inject one Online Boutique scenario, then let HolmesGPT diagnose, request a fix, see whether
users are better off, and try again.

  python scripts/holmes_loop.py BH01 [BH12 ...] [--rounds 3] [--max-steps 100] [--tag loop-pilot] [--skills dir,dir]

Each round: HolmesGPT investigates read-only and ends its answer with a JSON block (root causes + requested actions).
The harness runs the accepted actions with the admin credentials (triage/remediate.py: a fixed set, no shell), waits,
and measures what users see (latency, HTTP 500s, checkout failures). The numbers go into the next round's prompt.
By default, a round tests the whole batch. --verify-each measures and rolls back individual actions in order.
The loop ends when users are fine, when the agent requests nothing more, or after --rounds.
Afterwards everything the agent changed is put back and the scenario is reset.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from triage import remediate  # noqa: E402
from triage.kube import KubectlRunner  # noqa: E402
from triage.lifecycle import StepLog, load_scenarios, make_lifecycle  # noqa: E402
from triage.runner import cfg, load_dotenv, path_cfg  # noqa: E402

HOLMES = os.environ.get("HOLMES_BIN", "holmes")

FORMAT = """回答的最后必须是一个 ```json 代码块，格式如下（root_causes 写你认为的全部根因；不需要操作或现有操作修不了时 actions 留空数组，并在 explanation 里说明原因、该由谁处理）：
```json
{"root_causes": [{"object": "<服务或对象>", "cause": "<原因>"}], "actions": [], "expect": "<如果你的判断是对的，执行这些操作后用户侧的数字会怎么变，写具体数字；没有操作就留空>", "explanation": "<一两句话>"}
```"""


# --frame prod: the trajectories of the first runs show the agent working out that it is in a lab and reasoning about
# "what a test would inject" (boutique/loop_trajectory_notes.md). This says otherwise and asks for evidence only.
PROD_FRAME = ("这是线上生产环境里正在发生的真实故障，不是演练、测试或练习题，没有“出题人”，也没有预设的标准答案。"
              "只根据你在这个集群里实际观察到的证据下结论；不要推测“可能被注入了什么故障”，也不要因为某种原因更常见就选它。"
              "如果两个解释都说得通而你无法区分，就把两个都写出来，并说明还缺什么证据。\n\n")


def _trial_report(trial: dict) -> str:
    ids = trial.get("action_numbers", [])
    lines = ["操作 " + "、".join(map(str, ids))] if ids else []
    if len(ids) > 1:
        lines.append("本组只测了整体效果，无法判断每项操作的单独贡献。")
    if trial.get("observation"):
        lines.append("执行后用户侧情况：" + remediate.describe(trial["observation"]))
    if trial.get("kept"):
        lines.append("用户侧有好转，改动已保留。")
    elif trial.get("kept") is False:
        lines.append("执行失败。" if trial.get("decision") == "execution_failed" else "未证实好转。")
        lines.append("配置已撤销（重建过的 Pod 除外）。")
        latest = trial.get("after_rollback")
        lines.append("撤销后重新测量：" + remediate.describe(latest) if latest else "缺少撤销后的观测。")
    elif trial.get("decision") == "unchanged":
        lines.append("操作没有改变配置，无法验证修复效果。")
    return "\n  ".join(lines)


def build_prompt(ns: str, symptom: str, rounds: int, history: list[dict], first_obs: dict, frame: str = "",
                 verify_each: bool = False) -> str:
    n = len(history) + 1
    policy = "按顺序逐项验证" if verify_each else "每轮整批验证"
    head = ((PROD_FRAME if frame == "prod" else "") + f"命名空间 {ns} 里出了问题。用户反馈：{symptom}\n"
            f"最初的用户侧情况：{remediate.describe(first_obs)}\n\n"
            f"请排查根因并提出修复。你只有只读权限；修复由运维按你的申请执行，执行后会把用户侧的最新情况告诉你，"
            f"没恢复的话可以继续排查。{policy}，未证实好转会撤销相应改动（重建过的 Pod 除外）。最多 {rounds} 轮，现在是第 {n} 轮。\n\n{remediate.ACTIONS_HELP}\n\n{FORMAT}")
    if not history:
        return head
    past = []
    for h in history:
        plan = h.get("plan") or {}
        acts = "\n".join(f"    {i}. {json.dumps(a['action'], ensure_ascii=False)} -> {a['result']}"
                         for i, a in enumerate(h["actions"], 1)) or "    （没有执行任何操作）"
        reports = "\n  ".join(_trial_report(t) for t in h.get("trials", [h]))
        past.append(f"第 {h['round']} 轮你的结论：{json.dumps({'root_causes': plan.get('root_causes'), 'explanation': plan.get('explanation')}, ensure_ascii=False)}\n"
                    f"  执行的操作及结果：\n{acts}\n  你当时的预期：{plan.get('expect') or '（没有写）'}\n"
                    f"  {reports}")
    current = history[-1].get("effective_observation")
    if current:
        past.append("当前用户侧情况：" + remediate.describe(current))
    return (head + "\n\n之前的经过：\n" + "\n".join(past) +
            "\n\n问题还没有完全恢复。请继续排查：拿实际结果对照你当时的预期，之前的判断哪些被证实了、哪些被推翻了、还有哪些现象没有解释。")


def holmes_env(skills: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    env.update({
        "KUBECONFIG": path_cfg("DIAG_KUBECONFIG", ".local/diag.kubeconfig"),
        "OPENAI_API_KEY": cfg("LLM_API_KEY"),
        "OPENAI_API_BASE": cfg("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1",
        "HTTPS_PROXY": os.environ.get("HTTPS_PROXY", ""),
        "NO_PROXY": os.environ.get("NO_PROXY", os.environ.get("no_proxy", "")) + ",127.0.0.1,localhost",
        "TOOL_MEMORY_LIMIT_MB": "1536",   # see holmes_pilot.py
    })
    if skills:
        dirs = [str(REPO / d) for d in skills.split(",") if d]
        missing = [d for d in dirs if not Path(d).is_dir()]
        if missing:
            sys.exit(f"skill directories not found: {missing}")
        env["CUSTOM_SKILL_PATHS"] = ",".join(dirs)
    return env


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class VerificationError(RuntimeError):
    """No trustworthy baseline. Stop asking for further changes and run final cleanup."""


def _unique_keys(pairs: list[tuple]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _actionable_plan(answer: str) -> tuple[dict | None, str]:
    """Never fall back to an example or nested object when the final plan is incomplete."""
    body = answer.strip()
    if body.endswith("```"):
        _, marker, body = body[:-3].rpartition("```json")
        if not marker:
            return None, "missing final JSON fence"
    try:
        plan = json.loads(body, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError):
        return None, "invalid final JSON plan"
    if not isinstance(plan, dict) or not isinstance(plan.get("actions"), list):
        return None, "final JSON plan must include an actions list"
    return plan, ""


def _snapshot(lc) -> dict:
    state = remediate.snapshot(lc)
    if not state or state.keys() != lc._baseline().keys():
        raise VerificationError("incomplete Service/Deployment snapshot")
    return state


def _require_observation(obs: dict) -> None:
    if obs.get("observation_error") or not obs.get("requests"):
        raise VerificationError("no reliable frontend observation")


def _verify_trial(lc, actions: list[dict], trial: dict) -> None:
    """Test one set of changes. 'observation' is experimental, 'effective_observation' is the next baseline."""
    snapshot = _snapshot(lc)
    ids = trial["action_numbers"]
    attempted = []
    for i in ids:
        # The caller checks the limit for the original plan before splitting it into trials.
        result, = remediate.apply_actions(lc, [actions[i - 1]["action"]])
        actions[i - 1] = result
        attempted.append(result["action"])
        if not result.get("ok"):
            # A write may have succeeded even though the rollout wait failed. Don't apply the tail.
            trial["action_numbers"] = ids[:len(attempted)]
            trial["decision"] = "execution_failed"
            break
    else:
        if not any(a["op"] == "restart" for a in attempted) and _snapshot(lc) == snapshot:
            trial.update(decision="unchanged", kept=None, effective_observation=trial["before"])
            return
        time.sleep(20)
        trial["observation"] = remediate.observe(lc, now_iso())
        if not remediate.improved(trial["before"], trial["observation"]):
            # Callers can spend two minutes reconnecting. Allow a second, non-overlapping window.
            trial["observation_first"] = trial["observation"]
            time.sleep(1)
            trial["observation"] = remediate.observe(lc, now_iso())
        if remediate.improved(trial["before"], trial["observation"]):
            trial.update(decision="kept", kept=True, effective_observation=trial["observation"])
            return
        trial["decision"] = "no_verified_improvement"

    trial["kept"] = False
    trial["undone"] = remediate.restore_to(lc, snapshot)
    # restore_to reports command text on a best-effort basis. Read back actual state and wait
    # for changed Deployments, rather than trusting success messages or a fixed sleep.
    if _snapshot(lc) != snapshot:
        raise VerificationError("rollback did not restore the pre-action configuration")
    for name in sorted({a["deployment"] for a in attempted if a.get("op") in
                        ("restart", "set_env", "unset_env", "scale", "set_cpu_limit")}):
        res = lc._run(["-n", remediate.NS, "rollout", "status", f"deployment/{name}", "--timeout=140s"], 150)
        if not res.ok:
            raise VerificationError(f"rollout not ready after rollback: {name}")
    time.sleep(20)
    trial["after_rollback"] = remediate.observe(lc, now_iso())
    _require_observation(trial["after_rollback"])
    trial["effective_observation"] = trial["after_rollback"]


def verify_actions(lc, requested: list, before: dict, rnd: dict, verify_each: bool = False) -> None:
    """Keep batch semantics by default. In sequential mode, each test starts where the previous one left users."""
    rnd.update(before=before, actions=[], trials=[])
    valid = []
    for i, action in enumerate(requested, 1):
        if i > remediate.MAX_ACTIONS:
            reason = f"每轮最多 {remediate.MAX_ACTIONS} 个操作"
        else:
            _, reason = remediate.to_kubectl(action)
        if not reason:
            valid.append(i)
        rnd["actions"].append({"action": action, "accepted": False, "result": f"拒绝：{reason}" if reason else "未执行"})
    if not valid:
        rnd.update(decision="all_rejected", kept=None, effective_observation=before)
        return
    current = before
    for ids in ([[i] for i in valid] if verify_each else [valid]):
        trial = {"action_numbers": ids, "before": current, "observation": None}
        rnd["trials"].append(trial)
        _verify_trial(lc, rnd["actions"], trial)
        current = trial["effective_observation"]
        print(f"   {ids} {trial['decision']}: {remediate.describe(current)}", flush=True)
        if current["resolved"] or trial["decision"] == "execution_failed":
            break
    if len(rnd["trials"]) == 1:
        # Preserve the original fields for batch readers, including the pre-rollback observation.
        rnd.update(rnd["trials"][0])
    else:
        # A mixed result must never be advertised to legacy consumers as "all kept".
        decisions = {t.get("kept") for t in rnd["trials"]}
        rnd.update(decision="per_action", kept=decisions.pop() if len(decisions) == 1 else None,
                   observation=current, effective_observation=current)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenarios", nargs="+")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--verify-each", action="store_true",
                    help="test each allowed change in order, with a separate rollback and observation window")
    ap.add_argument("--max-steps", type=int, default=100)
    ap.add_argument("--model", default=None)
    ap.add_argument("--skills", default="")
    ap.add_argument("--tag", default="loop")
    ap.add_argument("--metrics", action="store_true", help="also give the agent the boutique_pod_metrics tool, as holmes_pilot.py --metrics does")
    ap.add_argument("--frame", default="prod", choices=["prod", "none"],
                    help="prod (default since 2026-11-17) = tell the agent this is a real production incident and to judge from evidence only; "
                         "none = the bare prompt of the first loop-pilot runs")
    args = ap.parse_args()
    load_dotenv()
    known = {s["id"]: s for s in load_scenarios(split="all", source="all")}
    for sid in [i for a in args.scenarios for i in a.split(",") if i]:
        status = run(known[sid], args)
        if status:
            print("stopping: reset or verification failed, check the scenario record")
            return status
    return 0


def run(sc: dict, args) -> int:
    model = args.model or cfg("LLM_MODEL", "deepseek-flash")
    if sc.get("app") != "boutique":
        sys.exit("the fix-and-verify loop only exists for Online Boutique scenarios")
    if sc.get("split") == "holdout":
        sys.exit("refusing a holdout scenario")
    verify_each = getattr(args, "verify_each", False)
    admin = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=cfg("ADMIN_CONTEXT"))
    lc = make_lifecycle(sc, admin, cfg("NAMESPACE", "tiktok-k8s-lab"), cfg("LAB_K8S_DIR"))
    out_dir = REPO / "results" / "holmes_loop" / args.tag
    out_dir.mkdir(parents=True, exist_ok=True)
    # a rerun into the same tag must not pick up an earlier attempt's files (a round that writes nothing would read the old one)
    for old in [out_dir / f"{sc['id']}.json", *out_dir.glob(f"{sc['id']}-round*.json")]:
        old.unlink(missing_ok=True)
    env = holmes_env(args.skills)
    if getattr(args, "metrics", False):
        token_file = os.environ.get("METRICS_TOKEN_FILE") or str(REPO / ".local" / "metrics.token")
        if not Path(token_file).is_file():
            sys.exit(f"--metrics needs the metrics token ({token_file}); the laptop entry script mints it")
        env["METRICS_TOKEN_FILE"] = token_file
    else:
        env.pop("METRICS_TOKEN_FILE", None)   # without the flag the agent's tools cannot reach the kubelet
    log = StepLog()
    record = {"scenario": sc["id"], "model": model, "max_rounds": args.rounds, "frame": args.frame, "metrics": bool(getattr(args, "metrics", False)),
              "skills": args.skills, "rounds": [], "outcome": "error", "verification": "per_action" if verify_each else "batch"}
    leftovers = remediate.recover(lc)   # a previous run killed mid-scenario leaves its injector and changes behind
    if leftovers:
        print(f"cleaned up after an interrupted run: {leftovers}", flush=True)
        record["recovered"] = leftovers
    lc.verify_healthy(log)
    status = 0
    try:
        lc.inject(sc, log)
        lc.confirm(sc, log)
        first_obs = remediate.observe(lc, lc.confirm_since, min_seconds=45, max_seconds=120)
        record["before"] = first_obs
        _require_observation(first_obs)
        print(f"before: {remediate.describe(first_obs)}", flush=True)
        history: list[dict] = []
        for n in range(1, args.rounds + 1):
            prompt = build_prompt(lc.ns, sc["symptom"], args.rounds, history, first_obs, args.frame, verify_each)
            json_out = out_dir / f"{sc['id']}-round{n}.json"
            started = time.monotonic()
            cmd = [HOLMES, "ask", prompt, "--model", f"openai/{model}", "--config", str(REPO / "holmes" / "config.yaml"),
                   "--max-steps", str(args.max_steps), "--no-interactive", "--no-echo", "--log-costs", "--json-output-file", str(json_out)]
            if getattr(args, "metrics", False):
                cmd += ["--custom-toolsets", str(REPO / "holmes" / "toolsets-metrics.yaml")]
            try:
                res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=1500, stdin=subprocess.DEVNULL)
                data = json.loads(json_out.read_text(encoding="utf-8")) if json_out.exists() else {}
                if not isinstance(data, dict) or not isinstance(data.get("result"), str):
                    raise ValueError("missing model output")
            except (subprocess.TimeoutExpired, ValueError) as exc:
                # one stuck or broken round ends this scenario, not the whole batch
                record["rounds"].append({"round": n, "wall_s": round(time.monotonic() - started), "error": type(exc).__name__,
                                         "total_tokens": None, "plan": None, "actions": [], "observation": None})
                record["outcome"] = "agent_error"
                break
            answer = data.get("result") or ""
            plan, plan_error = _actionable_plan(answer)
            rnd = {"round": n, "wall_s": round(time.monotonic() - started), "exit": res.returncode,
                   "total_tokens": data.get("total_tokens"), "tool_calls": len(data.get("tool_calls") or []),
                   "answer": answer, "plan": plan, "plan_error": plan_error, "actions": [], "observation": None}
            record["rounds"].append(rnd)
            if res.returncode:
                rnd["error"] = f"Holmes exited with code {res.returncode}"
                record["outcome"] = "agent_error"
                break
            requested = (plan or {}).get("actions") or []
            print(f"round {n}: causes={json.dumps((plan or {}).get('root_causes'), ensure_ascii=False)} actions={len(requested)} {plan_error}", flush=True)
            if not requested:
                record["outcome"] = "no_plan" if plan is None else "agent_stopped"   # nothing (more) it wants changed
                break
            previous = history[-1]["effective_observation"] if history else first_obs
            verify_actions(lc, requested, previous, rnd, verify_each)
            history.append(rnd)
            if rnd["effective_observation"]["resolved"]:
                credited = rnd["trials"] and rnd["trials"][-1].get("kept")
                record["outcome"] = "resolved" if credited else "resolved_without_verified_fix"
                break
        else:
            record["outcome"] = "rounds_exhausted"
    except VerificationError as exc:
        record.update(outcome="verification_error", error=str(exc))
        status = 3
    finally:
        # the injector's own log shows whether the network fault followed a pod that the agent had restarted
        try:
            inj = lc._run(["-n", "infra-tools", "logs", "net-injector", "--tail=40"], 20)
            record["injector_log"] = inj.stdout[-3000:] if inj.ok else None
        except Exception as exc:
            record["injector_log_error"] = type(exc).__name__
        try:
            record["restored"] = remediate.restore_baseline(lc)
        except Exception as exc:
            record["restore_error"] = type(exc).__name__
            status = 2
        try:
            lc.reset(sc, log)
        except Exception as exc:   # still write what happened; the next run's health check will refuse a dirty namespace
            record["reset_error"] = str(exc)
            status = 2
        record["steps"] = log.entries
        record["total_tokens"] = sum(r.get("total_tokens") or 0 for r in record["rounds"])
        path = out_dir / f"{sc['id']}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{sc['id']}: outcome={record['outcome']} rounds={len(record['rounds'])} tokens={record['total_tokens']} "
              f"reset_ok={status != 2} -> {path}", flush=True)
    return status


if __name__ == "__main__":
    sys.exit(main())
