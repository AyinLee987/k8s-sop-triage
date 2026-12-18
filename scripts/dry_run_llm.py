"""Run against the fake cluster. Only text and code require a model API key.

Checks what offline tests with a scripted model cannot:
  * the provider accepts our tool schemas and returns tool calls,
  * the model actually ends by calling submit_diagnosis / returns parseable JSON,
  * real token usage and cost per diagnosis, per arm.

  python scripts/dry_run_llm.py                       # all fake scenarios x arms text,code,rule, 1 repetition
  python scripts/dry_run_llm.py --arms rule          # no model client or preflight
  python scripts/dry_run_llm.py --scenario R05,R11 --arms code
  python scripts/dry_run_llm.py --max-cost 1.0        # stop once spend reaches $1 (default 2)

Results go to results/dryrun-<time>.jsonl (same format as real runs) and a report is printed.
The fake cluster only knows the data coded in tests/fake_cluster.py, so accuracy here is a smoke signal
about prompts and plumbing, NOT a result for the write-up.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "tests"))

from fake_cluster import GENERATED_STATE, NS, SCENARIO_STATE, FakeCluster

from triage.agents import ARM_HELP, ARMS
from triage.budget import Budget, BudgetExceeded
from triage.dry_cost import DryRunMeter
from triage.kube import FakeRunner
from triage.lifecycle import load_scenarios
from triage.llm import LLMClient
from triage.report import render
from triage.runner import cfg, diagnose_once, load_dotenv, make_budget, versions

STATES = {**SCENARIO_STATE, **GENERATED_STATE}
SINCE = "2026-11-20T10:01:00Z"


def preflight(llm: DryRunMeter) -> bool:
    """One tiny plain call and one tool call, so config problems show up before spending on the full run."""
    try:
        r = llm.chat([{"role": "user", "content": "只回复两个字母：ok"}], Budget(total_seconds=60, max_model_calls=1))
        print("[ok] 模型可以连通")
        tool = {"type": "function", "function": {"name": "ping", "description": "连通性测试",
                                                 "parameters": {"type": "object", "properties": {"x": {"type": "string"}}, "required": ["x"]}}}
        r = llm.chat([{"role": "user", "content": "请调用 ping 工具，参数 x 填 hello。"}],
                     Budget(total_seconds=60, max_model_calls=1), tools=[tool])
        if r.tool_calls and r.tool_calls[0]["name"] == "ping":
            print("[ok] 模型支持工具调用")
            return True
        print("[FAIL] 模型没有返回工具调用，跳过模型诊断。")
    except BudgetExceeded as exc:
        print(f"[FAIL] 预检停止，原因是 {exc.reason}。")
    return False


def _selection(p, raw, allowed, option):
    parts = [s.strip() for s in raw.split(",")]
    if not all(parts) or len(set(parts)) != len(parts) or not set(parts) <= set(allowed):
        p.error(f"{option} 含空项、重复项或不支持的值")
    return parts


def _prices(p):
    try:
        rates = float(cfg("PRICE_INPUT_PER_M", "0.30")), float(cfg("PRICE_OUTPUT_PER_M", "1.20"))
    except ValueError:
        p.error("模型单价必须是有限的非负数")
    if not all(math.isfinite(v) and v >= 0 for v in rates):
        p.error("模型单价必须是有限的非负数")
    return rates


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--scenario", help=f"comma-separated ids, default all {len(STATES)} fake scenarios")
    p.add_argument("--arms", default="text,code,rule", help=ARM_HELP + " Use rule alone for a key-free run.")
    p.add_argument("--reps", type=int, default=1)
    p.add_argument("--max-cost", type=float, default=2.0, help="USD stop threshold, zero allows only rule")
    a = p.parse_args()
    if a.reps < 1 or not math.isfinite(a.max_cost) or a.max_cost < 0:
        p.error("重复次数必须为正，费用阈值必须为有限的非负数")
    arms = _selection(p, a.arms, ARMS, "--arms")
    wanted = list(STATES) if a.scenario is None else _selection(p, a.scenario, STATES, "--scenario")
    scenarios = [s for s in load_scenarios(split="all", source="all") if s["id"] in wanted]
    if not scenarios or sorted(s["id"] for s in scenarios) != sorted(wanted):
        p.error("选中的场景没有唯一的模拟输入")
    load_dotenv()
    try:
        limits = make_budget()
    except ValueError:
        p.error("调用上限或超时配置无效")
    if not (math.isfinite(limits.total_seconds) and limits.total_seconds > 0
            and math.isfinite(limits.per_call_timeout) and limits.per_call_timeout > 0
            and limits.max_tool_calls >= 0 and limits.max_model_calls >= 0):
        p.error("调用上限或超时配置无效")
    if not a.max_cost or not limits.max_model_calls:
        allowed = [name for name in arms if not ARMS[name].uses_llm]
        if allowed != arms:
            print("模型额度为零，已跳过所有模型预检和模型诊断。")
        if not allowed:
            return 1
        arms = allowed

    out = REPO / "results" / f"dryrun-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:10]}.jsonl"
    llm = None
    price_in = price_out = 0.0
    if any(ARMS[name].uses_llm for name in arms):
        price_in, price_out = _prices(p)
        if not cfg("LLM_API_KEY", "").strip():
            print("缺少 LLM_API_KEY。可以用 --arms rule 运行纯规则测试。")
            return 1
        out.parent.mkdir(parents=True, exist_ok=True)
        llm = DryRunMeter(LLMClient(max_retries=0), a.max_cost, price_in, price_out, out.with_suffix(".cost.json"))
        print(f"试跑费用记录写入 {llm.path}")
        passed = preflight(llm)
        llm.preflight = False
        print(f"预检已知费用估计为 ${llm.known}，用量未知 {llm.unknown} 次。")
        if not passed:
            return 1

    out.parent.mkdir(parents=True, exist_ok=True)
    records, ver = [], versions(profile="dry")
    skipped = 0
    print(f"\n{len(scenarios)} 个假集群场景 × {','.join(arms)} × {a.reps} 次，结果写入 {out}\n")
    from triage.grader import grade
    from triage.schema import Diagnosis
    for sc in scenarios:
        for rep in range(1, a.reps + 1):
            for arm in arms:
                if ARMS[arm].uses_llm and llm.stop_reason():
                    skipped += 1
                    continue
                runner = FakeRunner(FakeCluster(STATES[sc["id"]]).handle)
                rec = {"run_id": uuid.uuid4().hex[:10], "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "dry_run": True,
                       "scenario": sc["id"], "split": sc["split"], "scenario_kind": sc.get("kind"),
                       "template": sc.get("template"), "mechanism": sc.get("mechanism") or sc["answer"]["cause_category"],
                       "arm": arm, "rep": rep, "versions": ver, "env_failure": None}
                rec.update(diagnose_once(arm, llm if ARMS[arm].uses_llm else None, runner, NS, sc["symptom"], SINCE,
                                         price_in, price_out, budget_factory=make_budget))
                rec["grade"] = grade(Diagnosis(**rec["diagnosis"]), sc["answer"])
                if ARMS[arm].uses_llm and llm.unknown:
                    rec["cost_incomplete"] = True
                    rec["unreported_model_calls"] = llm.unknown
                records.append(rec)
                with out.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                d, g = rec["diagnosis"], rec["grade"]
                print(f"{sc['id']:24s} {arm:5s} {'对' if g['correct'] else '错'}  status={d['status']:16s} "
                      f"category={d['cause_category']:22s} 工具{rec['budget']['tool_calls']:2d} 模型{rec['budget']['model_calls']:2d} "
                      f"{rec['budget']['wall_seconds']:5.1f}s ${rec['cost_usd']:.4f}  停止原因={rec['stop_reason']}")
    print("\n" + render(records))
    if llm:
        print(f"含预检的已知费用估计为 ${llm.known}，用量未知 {llm.unknown} 次。")
        if llm.stop_reason():
            print(f"停止后续模型请求，原因是 {llm.stop_reason()}，跳过 {skipped} 次诊断。")
        if llm.unknown or llm.invalid_response or not records:
            return 1
    print("模拟集群试跑只用于检查提示词和执行过程。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
