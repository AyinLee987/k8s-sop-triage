"""Small experiment on single-cause anchoring: the agent finds one real cause and explains every symptom with it.

  python scripts/anchoring_pilot.py --scenarios CV05,CL02 --arms base,m2,m6,m5 --repeats 1 --tag anch1 \
      --skills holmes/skills/svc-sop-v0 --metrics

Four ways of asking, one injection per (scenario, arm, repeat), everything else as in scripts/holmes_pilot.py:

  base  the prompt of holmes_pilot.py, unchanged.
  m2    coverage check: first list the findings without diagnosing, then diagnose and account for every finding.
        After the two-step prompt of Sonoda et al. (Jpn J Radiol 2024: summarise the case into categories first, then
        diagnose "based on the summarized information") and the covering idea of classic diagnosis. Same answer format.
  m6    answer format only: the minimal set of independent root causes, propagation edges, and for every symptom
        whether it is explained. After the agent_output.json of IBM's ITBench SRE agent prompt (entities with
        contributing_factor / reasoning / evidence, propagations, alerts_explained with an "explained" flag, and the
        rule not to mark both a cause and its derived symptom as a cause). No change to how it is told to investigate.
  m5    independent review with a clean context, after the roles of Ke et al. (JMIR 2024; arXiv 2401.14589): the agent
        gives a first diagnosis (= base); a colleague who only sees the incident and that report plays devil's advocate
        ("critically appraise the initial diagnosis, pinpoint inconsistencies, advocate alternatives"); a senior
        engineer names the biases and decides; if the senior does not accept, a fresh agent session reinvestigates with
        the first conclusion and the objections. The two reviewers have no tools and do not see the tool calls.

  re    control for m5: the same first diagnosis, then a fresh agent session is simply asked to investigate again and
        check it. No reviewers. Tells whether m5 helps because of what the reviewers say or only because of a second look.

The papers print role descriptions, not the prompts themselves (Ke et al.) or only parts of them; the wording here is
ours. Only learning and validation scenarios are accepted: this tunes the method, test scenarios stay out of it.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess  # noqa: F401 - process boundary for offline test doubles
import sys
import time
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

import holmes_loop
import holmes_pilot

from triage import holmes_io, observation_stats, remediate, traffic_scope
from triage.batch_journal import lock
from triage.kube import KubectlRunner
from triage.lifecycle import Lifecycle, StepLog, load_scenarios, make_lifecycle
from triage.runner import cfg, load_dotenv, path_cfg

HOLMES = os.environ.get("HOLMES_BIN", "holmes")
ARMS = ("base", "m2", "m6", "m5", "re")

M2_STEPS = """排查分两步做，顺序不能反：先整理发现，再下诊断。

第一步：只整理发现，不下结论。把观察到的异常整理成一张症状清单，至少包括：每一类用户请求（按接口分）现在的耗时或错误率、它健康时的水平、它调用了哪些下游各几次；以及各个 Pod 上看到的异常（限流、探针失败、重启、配置和上一版不一致等）。这一步不要写任何原因。

第二步：根据这张清单做诊断。下结论之前逐条核对：清单里的每一条症状由哪个原因解释、经过怎样的路径、证据是什么，这个原因能解释这条症状的多大一部分（例如多出来的毫秒数里它占多少），要写出估算。只要有一条症状没有被解释，或者只被解释了一部分，就把它标成“未解释”并继续排查，直到每一条都有证据支撑的解释，或者你确认在现有权限下已经查不下去。"""

M6_FORMAT = """回答的最后必须是一个 ```json 代码块，格式如下，三个字段都必须出现（没有内容时写空数组）：
```json
{"entities": [{"object": "<命名空间/类型/名字，写成 boutique/Deployment/某服务 这样的形式>", "independent_cause": true, "mechanism": "<network | cpu | config | app | unknown>", "reasoning": "<简短说明>", "evidence": "<依据的观察>"}],
 "propagations": [{"source": "<对象>", "target": "<对象>", "effect": "<source 的问题怎样表现在 target 上>"}],
 "symptoms_explained": [{"symptom": "<一条观察到的症状，带数字>", "explained": true, "by": ["<entities 里的 object>"], "explanation": "<它怎样、在多大程度上解释了这条症状>"}]}
```
要求：
- entities 里 independent_cause 为 true 的对象，合起来应当是能解释全部症状的最小的一组互相独立的根因。
- 只是被别的对象拖累、自身没有问题的对象，independent_cause 写 false，并在 propagations 里加一条从原因指向它的边。不要把一个原因和由它派生出来的症状都标成 independent_cause=true。
- symptoms_explained 要覆盖你观察到的每一条症状；现有原因解释不了、或者只能解释一部分的，explained 写 false。"""

# What the investigating agent can and cannot do. The reviewers of the first run (2026-11-23) were not told and asked
# for checks nobody could make: restore the CPU limit, add tracing, exec into a pod.
LIMITS = """排查的同事只有只读权限：能看 boutique 命名空间里的对象（Deployment、ReplicaSet、Pod、Service、EndpointSlice、事件）和各 Pod 的日志，另有一张各 Pod 的资源指标表（CPU 用量和被限流的周期占比、内存、网卡收发和丢包计数）。不能修改任何配置，不能进容器执行命令，看不到节点，没有链路追踪。你提出的检查必须是在这些条件下做得到的。"""

DEVIL = """你是值班团队里的另一位工程师。你的同事刚对一次线上故障给出了初步诊断。你的任务是专门唱反调：严格审视这份初步诊断，指出其中前后不一致、证据不足的地方，并为其他可能的原因辩护。
你没有参与排查，手里只有下面的故障描述和同事的报告；不要假设报告之外的事实。

做法：
1. 把报告里出现的每一条观察逐条列出来（带数字的症状、各服务日志时间的对比、指标、事件）。
2. 对每一条判断：初步诊断给出的原因能不能解释它？能解释多大一部分（按数量级估算）？哪些观察被用来支持结论，哪些被提到却没有用上，哪些和结论相矛盾？
3. 提出至少一个替代的或额外的原因，说明它能解释哪些没有被解释的观察。
4. 列出能把这些解释区分开的具体检查。
不要因为初步诊断看起来有道理就附和。

""" + LIMITS

SENIOR = """你是这个团队里经验最丰富的工程师，负责把关。下面有两位同事的意见：一份初步诊断，一份针对它的质疑。你的任务是指出初步诊断里可能存在的认知偏差（例如锚定在第一个找到的原因上、只找支持自己结论的证据、过早下结论），并引导团队得到更完整、更准确的诊断。

判断时看三点：初步诊断里的每个原因有没有证据支撑；这些原因合起来能不能解释全部症状（包括数量级）；质疑里提出的问题是否成立。
不要为了显得周全而凭空增加原因：如果初步诊断已经解释了全部症状，就认可它。

最后必须输出一个 ```json 代码块：
```json
{"verdict": "<accept 或 reinvestigate>", "biases": ["<发现的偏差，没有就留空数组>"], "unexplained": ["<还没有被解释的症状>"], "checks": ["<接下来要做的具体检查，最多 5 条>"]}
```

""" + LIMITS


def head(sc: dict, ns: str, first_obs: dict) -> str:
    return (holmes_pilot.PROD_FRAME + f"命名空间 {ns} 里出了问题。用户反馈：{sc['symptom']}\n"
            f"监控看到的用户侧情况：{remediate.describe(first_obs)}\n\n")


TASK = "请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n"


def build_prompt(arm: str, sc: dict, ns: str, first_obs: dict) -> str:
    """The first (for base / m2 / m6: the only) prompt of an arm. base and m5 are exactly holmes_pilot's prompt."""
    if arm in ("base", "m5", "re"):
        return holmes_pilot.build_prompt(sc, ns, "prod", first_obs)
    if arm == "m2":
        return head(sc, ns, first_obs) + TASK + M2_STEPS + "\n\n" + holmes_pilot.FORMAT
    if arm == "m6":
        return head(sc, ns, first_obs) + TASK + M6_FORMAT
    raise ValueError(arm)


def incident(sc: dict, first_obs: dict) -> str:
    return f"## 故障描述\n用户反馈：{sc['symptom']}\n监控看到的用户侧情况：{remediate.describe(first_obs)}"


def last_json(text: str) -> dict | None:
    """Accept a final JSON object only. Never fall back to an earlier example or duplicate field."""
    decision, _ = holmes_io.diagnosis_block(text)
    return decision


def _diagnosis(text: str, arm: str) -> dict | None:
    report = last_json(text)
    if not report or report.get("error"):
        return None
    field = "entities" if arm == "m6" else "root_causes"
    claims = report.get(field)
    if not isinstance(claims, list):
        return None
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("object"), str) or not claim["object"].strip():
            return None
        if arm == "m6":
            if type(claim.get("independent_cause")) is not bool:
                return None
        elif not isinstance(claim.get("cause"), str) or not claim["cause"].strip():
            return None
    if arm == "m6" and any(not isinstance(report.get(k), list) for k in ("propagations", "symptoms_explained")):
        return None
    return report


def _conclusion(text: str) -> str:
    report = _diagnosis(text, "base")
    if report is None:
        raise ValueError("no valid first diagnosis")
    return json.dumps(report, ensure_ascii=False)


def verdict_of(senior_reply: str, *, require_explicit: bool = False) -> str:
    """An unreadable historical review did not clear the diagnosis. It cannot authorize a new paid call."""
    decision = last_json(senior_reply)
    verdict = str((decision or {}).get("verdict") or "").strip().lower()
    if verdict in ("accept", "reinvestigate") and not decision.get("error") and all(
        isinstance(decision.get(k, []), list) and all(isinstance(v, str) for v in decision.get(k, []))
        for k in ("biases", "unexplained", "checks")
    ):
        return verdict
    if require_explicit:
        raise ReviewFailure("invalid_review", 0)
    return "reinvestigate"


def second_prompt(sc: dict, ns: str, first_obs: dict, first_answer: str, devil: str, senior: str) -> str:
    shown = _conclusion(first_answer)
    return (head(sc, ns, first_obs) + "你之前对这次故障给出过一份初步诊断，团队复核后有不同意见。\n\n"
            f"## 你的初步诊断（结论部分）\n{shown}\n\n## 同事的质疑\n{devil.strip()}\n\n## 资深工程师的意见\n{senior.strip()}\n\n"
            "请带着这些意见重新排查：用工具核实上面列出的检查项，初步诊断可以保留、推翻或补充。然后给出你认为最可能的诊断；"
            "如果还有一个不能排除的备选，也写出来。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n" + holmes_pilot.FORMAT)


def recheck_prompt(sc: dict, ns: str, first_obs: dict, first_answer: str) -> str:
    """The `re` arm: a second look with no review. The same first conclusion as in second_prompt, and nothing else."""
    shown = _conclusion(first_answer)
    return (head(sc, ns, first_obs) + "你之前对这次故障给出过一份初步诊断。\n\n"
            f"## 你的初步诊断（结论部分）\n{shown}\n\n"
            "请重新排查一遍并核实这份诊断：它可以保留、推翻或补充。然后给出你认为最可能的诊断；"
            "如果还有一个不能排除的备选，也写出来。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n" + holmes_pilot.FORMAT)


def ask_agent(prompt: str, out: Path, env: dict, model: str, max_steps: int, metrics: bool) -> dict:
    cmd = [HOLMES, "ask", prompt, "--model", f"openai/{model}", "--config", str(REPO / "holmes" / "config.yaml"),
           "--max-steps", str(max_steps), "--no-interactive", "--no-echo", "--log-costs"]
    if metrics:
        cmd += ["--custom-toolsets", str(REPO / "holmes" / "toolsets-metrics.yaml")]
    return holmes_loop.invoke_holmes(cmd, env, out, save_prompt=True)


def _prompt(data: dict) -> str:
    text = data.get("prompt")
    return text.replace("\r\n", "\n") if isinstance(text, str) else ""


def _same_question(prompt: str, data: dict, staged: Path) -> bool:
    try:
        return _prompt(data) == prompt.replace("\r\n", "\n") == _prompt(holmes_io.read_response(staged))
    except (OSError, ValueError, RecursionError):
        return False


def _investigate(arm: str, prompt: str, out: Path, env: dict, model: str, args) -> dict:
    """Validate the arm's actual report before publishing it or spending on the next stage."""
    if out.exists() or out.is_symlink():
        raise SystemExit("existing anchoring output")
    with TemporaryDirectory(dir=out.parent, prefix=".anchor-") as folder:
        staged = Path(folder) / out.name
        data = ask_agent(prompt, staged, env, model, args.max_steps, args.metrics)
        wrong_question = not data.get("error") and not _same_question(prompt, data, staged)
        if wrong_question or (not data.get("error") and _diagnosis(data.get("result"), arm) is None):
            data = {k: data[k] for k in ("exit", "wall_s", "num_llm_calls", "total_tokens",
                                         "prompt_tokens", "completion_tokens", "cached_tokens") if k in data}
            data.update(error="incompatible_anchoring_output" if wrong_question else "invalid_report", usage_incomplete=True)
            holmes_io.write_atomic(out, json.dumps(data))
        else:
            staged.rename(out)
    return data


class ReviewFailure(RuntimeError):
    def __init__(self, code, tokens):
        super().__init__(code)
        self.tokens = tokens


def _review_error(text: str) -> bool:
    """An error envelope is not a critique. Leave quoted log snippets in free text alone."""
    text = text.strip()
    fence = chr(96) * 3
    if text.startswith(fence) and text.endswith(fence):
        text = re.sub(r"^json\b", "", text[3:-3].strip(), flags=re.IGNORECASE).strip()
    if not text.startswith("{") or not text.endswith("}"):
        return False
    try:
        data = holmes_io.parse_object(text)
    except json.JSONDecodeError:
        return False  # Free text may start and end with distinct quoted objects.
    except (ValueError, RecursionError):
        return True  # Ambiguous object, e.g. duplicate error fields.
    return holmes_io.outcome_problem(data) is not None


def _check_critique(text: str):
    if not isinstance(text, str) or not text.strip():
        raise ReviewFailure("review returned no complete text", 0)
    if _review_error(text):
        raise ReviewFailure("review_failed", 0)


def ask_reviewer(system: str, user: str, model: str) -> tuple[str, int]:
    """One plain model call: no tools, no history. Same model as the agent, so the arm changes the process, not the model."""
    from openai import OpenAI
    client = OpenAI(api_key=cfg("LLM_API_KEY"), base_url=cfg("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1",
                    max_retries=0)
    used = 0
    for _ in range(2):   # the model reasons before it answers, and the limit covers both. With 8000 the reply was empty
        # (all four devil's-advocate replies of 2026-11-23); with 20000 it was cut off after 314 characters (2026-11-24).
        # Measured on that report: about 11000 tokens of reasoning and 5500 of answer.
        try:
            r = client.chat.completions.create(model=model, temperature=0, max_tokens=64000,
                                               messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
            count = getattr(getattr(r, "usage", None), "total_tokens", None)
            # Never spend on a retry or another stage when the last bill is unknown.
            if not holmes_io.valid_counter(count):
                raise ValueError("missing review usage")
            used += count
            choice = r.choices[0]
            if (any(holmes_io.reported_error(getattr(part, "error", None)) for part in (r, choice, choice.message))
                    or holmes_io.reported_error(getattr(choice.message, "refusal", None))
                    or any(getattr(part, "finish_reason", None) not in (None, choice.finish_reason)
                           for part in (r, choice.message))
                    or choice.finish_reason not in ("stop", "length")):
                raise ValueError("review provider failure")
            content = choice.message.content
            text = "" if content is None else content.strip()
            if not isinstance(text, str) or _review_error(text):
                raise ValueError("invalid review response")
            text.encode("utf-8")  # The next request and the saved review both need valid Unicode.
        except Exception:  # noqa: BLE001 - never disclose provider errors or retry transport failures
            raise ReviewFailure("review_failed", used) from None
        if choice.finish_reason == "stop":
            if not text:
                raise ReviewFailure("review returned no complete text", used)
            return text, used
    raise ReviewFailure("review returned no complete text twice", used)


def _check_new(out: Path, arm: str):
    files = [out]
    if arm in ("m5", "re"):
        files.extend(out.with_name(out.stem + suffix) for suffix in ("-a1.json", "-a2.json"))
    if any(p.exists() or p.is_symlink() for p in files):
        raise SystemExit("existing anchoring output, check usage and choose a fresh tag")


def _prompt_digest(stage: dict) -> str:
    return sha256(_prompt(stage).encode("utf-8")).hexdigest()


def _complete_output(path: Path, arm: str, *, before: dict | None = None) -> bool:
    """A matching historical checksum alone cannot show that the older parser accepted a final report."""
    try:
        data = holmes_io.read_response(path)
        if holmes_io.problem(data) or _diagnosis(data["result"], arm) is None:
            return False
        if before is not None:
            # Multi-stage answers save the observation. Single-stage answers retain the actual question.
            if (arm in ("re", "m5") or "before" in data) and data.get("before") != before:
                return False
            if arm not in ("re", "m5") or "prompt" in data:
                prompt = _prompt(data)
                marker = "\n监控看到的用户侧情况："
                if prompt.count(marker) != 1 or marker + remediate.describe(before) + "\n\n" not in prompt:
                    return False
        if arm in ("re", "m5") and _diagnosis(data.get("first_result"), arm) is None:
            return False
        if arm == "m5":
            review = data.get("review")
            if not isinstance(review, dict) or holmes_io.outcome_problem(review):
                return False
            _check_critique(review.get("devil"))
            verdict = verdict_of(review.get("senior"), require_explicit=True)
            if verdict != review.get("verdict") or (verdict == "accept" and data["result"] != data["first_result"]):
                return False
        if before is not None and arm in ("re", "m5"):
            # The merged answer's before field is written by the driver, not by either agent call.
            reports = [data["first_result"]]
            if arm == "re" or data["review"]["verdict"] == "reinvestigate":
                reports.append(data["result"])
            digests = []
            for number, report in enumerate(reports, 1):
                stage = holmes_io.read_response(path.with_name(f"{path.stem}-a{number}.json"))
                if (holmes_io.problem(stage) or stage["result"] != report
                        or "\n监控看到的用户侧情况：" + remediate.describe(before) + "\n\n" not in _prompt(stage)):
                    return False
                digests.append(_prompt_digest(stage))
            if data.get("stage_prompt_sha256") != digests:
                return False
        return True
    except (OSError, ValueError, RecursionError, ReviewFailure):
        return False


def run_one(sc: dict, arm: str, out: Path, args, env: dict, model: str, admin) -> dict:
    _check_new(out, arm)
    lc = make_lifecycle(sc, admin, cfg("NAMESPACE", "tiktok-k8s-lab"), cfg("LAB_K8S_DIR"))
    log = StepLog()
    rec = {"scenario": sc["id"], "arm": arm, "answer_file": str(out.relative_to(REPO)), "stages": []}
    leftovers = remediate.recover(lc)
    if leftovers:
        rec["recovered"] = leftovers
    lc.verify_healthy(log)
    settle = float(getattr(args, "settle", 0) or 0)
    try:
        if settle and hasattr(lc, "clean_slate"):
            # lc.inject() replaces every pod and injects at once, so the logs hold almost no healthy traffic to compare
            # with and the start-up noise (cold caches, .NET start-up throttling, refused connections) is seconds old.
            lc.clean_slate(log, sc)
            time.sleep(settle)
            Lifecycle.inject(lc, sc, log)
        else:
            lc.inject(sc, log)
    except Exception:
        lc.reset(sc, log)
        raise
    started = time.monotonic()
    try:
        lc.confirm(sc, log)
        first_obs = remediate.observe(lc, lc.confirm_since, min_seconds=45, max_seconds=120)
        if not observation_stats.current(first_obs, traffic_scope.POLL_WAIT):
            sys.exit("incompatible anchoring observation, check the collector before starting a new tag")
        rec["before"] = first_obs
        first_out = out.with_name(out.stem + "-a1.json") if arm in ("m5", "re") else out
        first = _investigate(arm, build_prompt(arm, sc, lc.ns, first_obs), first_out, env, model, args)
        rec["stages"].append({"stage": "agent", "tokens": first.get("total_tokens"), "llm_calls": first.get("num_llm_calls"), "wall_s": first.get("wall_s")})
        final = first
        if first.get("usage_incomplete"):
            rec["usage_incomplete"] = True
        if first.get("error"):
            rec["error"] = first["error"]
        elif arm in ("m5", "re") and rec.get("usage_incomplete"):
            # Keep the paid first report but do not spend on a follow-up with unknown prior usage.
            rec["error"] = "missing_usage"
        elif arm in ("m5", "re"):
            report = first.get("result") or ""
            review, verdict, again = None, "reinvestigate", None
            if arm == "m5":
                devil = senior = ""
                tokens = 0
                try:
                    devil, tokens = ask_reviewer(DEVIL, incident(sc, first_obs) + "\n\n## 同事的初步诊断报告\n" + report, model)
                    _check_critique(devil)
                    senior, t2 = ask_reviewer(SENIOR, incident(sc, first_obs) + "\n\n## 初步诊断报告\n" + report + "\n\n## 同事的质疑\n" + devil, model)
                    tokens += t2
                    verdict = verdict_of(senior, require_explicit=True)
                except Exception as exc:  # noqa: BLE001 - preserve billed tokens even when a reviewer fails
                    # Even a failed second reviewer can follow a fully billed first reviewer.
                    if isinstance(exc, ReviewFailure):
                        tokens += exc.tokens
                    rec["error"] = "review returned no complete text" if "no complete text" in str(exc) else "review_failed"
                    verdict = "error"
                rec["stages"].append({"stage": "review", "tokens": tokens, "verdict": verdict,
                                      "devil_chars": len(devil) if isinstance(devil, str) else 0,
                                      "senior_chars": len(senior) if isinstance(senior, str) else 0})
                review = {"devil": devil, "senior": senior, "verdict": verdict}
                if verdict == "reinvestigate":
                    again = second_prompt(sc, lc.ns, first_obs, report, devil, senior)
            else:
                again = recheck_prompt(sc, lc.ns, first_obs, report)
            if again:
                final = _investigate(arm, again, out.with_name(out.stem + "-a2.json"), env, model, args)
                rec["stages"].append({"stage": "agent2", "tokens": final.get("total_tokens"), "llm_calls": final.get("num_llm_calls"), "wall_s": final.get("wall_s")})
                if final.get("error"):
                    rec["error"] = final["error"]
            if not rec.get("error"):
                result = {"result": final["result"], "first_result": report, "review": review,
                          "stage_prompt_sha256": [_prompt_digest(stage) for stage in ([first, final] if again else [first])],
                          "total_tokens": sum(s.get("tokens") or 0 for s in rec["stages"]), "before": first_obs}
                if final.get("usage_incomplete"):
                    rec["usage_incomplete"] = result["usage_incomplete"] = True
                holmes_io.write_atomic(out, json.dumps(result, ensure_ascii=False, indent=1, allow_nan=False))
        rec["total_tokens"] = sum(s.get("tokens") or 0 for s in rec["stages"])
        rec["root_causes"] = None if rec.get("error") else (last_json(final["result"]) or {}).get(
            "root_causes" if arm != "m6" else "entities")
        if rec.get("error"):
            rec["usage_incomplete"] = True
            if not out.exists():
                holmes_io.write_atomic(out, json.dumps({"error": rec["error"], "total_tokens": rec["total_tokens"],
                                                        "usage_incomplete": True}))
    finally:
        rec["wall_s"] = round(time.monotonic() - started)
        lc.reset(sc, log)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenarios", required=True)
    ap.add_argument("--arms", default=",".join(ARMS))
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--tag", default=time.strftime("anch-%Y%m%d-%H%M%S"))
    ap.add_argument("--skills", default="holmes/skills/svc-sop-v0")
    ap.add_argument("--max-steps", type=int, default=100)
    ap.add_argument("--metrics", action="store_true")
    ap.add_argument("--settle", type=float, default=0, help="seconds of healthy traffic between the fresh pods and the fault "
                    "(0 = inject at once, as holmes_pilot.py does)")
    args = ap.parse_args()
    load_dotenv()
    known = {s["id"]: s for s in load_scenarios(split="all", source="all")}
    ids = [i for i in args.scenarios.split(",") if i]
    arms = [a for a in args.arms.split(",") if a]
    if not ids or len(ids) != len(set(ids)) or any(i not in known for i in ids):
        ap.error("expected distinct known scenarios")
    if not arms or len(arms) != len(set(arms)):
        ap.error("expected distinct arms")
    if args.repeats < 1 or args.max_steps < 1 or not math.isfinite(args.settle) or args.settle < 0:
        ap.error("expected positive repeats and steps and nonnegative settle time")
    if not re.fullmatch(r"[\w-][\w.+-]*", args.tag):
        ap.error("tag must be a single directory name")
    bad = [a for a in arms if a not in ARMS]
    if bad:
        sys.exit(f"unknown arms {bad}; choose from {ARMS}")
    wrong = [i for i in ids if known[i].get("pool") not in ("learn", "val")]
    if wrong:
        sys.exit(f"refusing {wrong}: this experiment tunes the method, so only learning and validation scenarios are allowed")
    model = cfg("LLM_MODEL", "deepseek-flash")
    env = holmes_loop.holmes_env(args.skills)
    if args.metrics:
        token_file = os.environ.get("METRICS_TOKEN_FILE") or str(REPO / ".local" / "metrics.token")
        if not Path(token_file).is_file():
            sys.exit(f"--metrics needs the metrics token ({token_file}); the laptop entry script mints it")
        env["METRICS_TOKEN_FILE"] = token_file
    else:
        env.pop("METRICS_TOKEN_FILE", None)
    admin = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=cfg("ADMIN_CONTEXT"))
    out_dir = REPO / "results" / "anchoring" / args.tag
    plan = [(sid, arm, rep) for rep in range(1, args.repeats + 1) for sid in ids for arm in arms]
    with lock(out_dir, "anchoring"):
        return _dispatch(out_dir, args, plan, known, env, model, admin)


def _dispatch(out_dir, args, plan, known, env, model, admin):
    runs_file = out_dir / "runs.jsonl"
    pending = out_dir / "pending.json"
    if pending.exists() or pending.is_symlink() or runs_file.is_symlink():
        sys.exit("interrupted anchoring batch, check usage and cluster state before choosing a new tag")
    try:
        runs = [holmes_io.parse_object(line) for line in runs_file.read_bytes().splitlines()] if runs_file.exists() else []
    except (OSError, ValueError, RecursionError):
        sys.exit("incompatible anchoring index, check usage and choose a new tag")
    if runs_file.exists() and not runs:
        sys.exit("incompatible empty anchoring index, check usage and choose a new tag")
    settings = {"skills": args.skills, "metrics": args.metrics, "settle": args.settle, "model": model, "max_steps": args.max_steps}
    versions = traffic_scope.revisions()
    paths = {(sid, arm, rep): out_dir / f"{sid}-{arm}-r{rep}.json" for sid, arm, rep in plan}
    done = set()
    # Pre-version runs can be inspected with a fully completed plan. Never append to an old tag.
    historical = bool(runs) and all(versions.keys().isdisjoint(row) for row in runs)
    if historical and len(runs) != len(paths):
        sys.exit("incompatible anchoring batch, old runs are read-only, choose a new tag")
    if not historical:
        settings.update(versions)
    for row in runs:
        if (not isinstance(row.get("scenario"), str) or not isinstance(row.get("arm"), str)
                or type(row.get("repeat")) is not int):
            sys.exit("incompatible anchoring index, check usage and choose a new tag")
        key = row["scenario"], row["arm"], row["repeat"]
        path = paths.get(key)
        if (path is None or key in done or row.get("error") or path.is_symlink() or not path.is_file()
                or any(row.get(k) != v for k, v in settings.items())
                or (not historical and not observation_stats.current(row.get("before"), traffic_scope.POLL_WAIT))
                or row.get("answer_file") != str(path.relative_to(REPO))
                or row.get("answer_sha256") != sha256(path.read_bytes()).hexdigest()
                or not _complete_output(path, row["arm"], before=None if historical else row["before"])):
            sys.exit("failed, incomplete or incompatible anchoring batch, check usage and choose a new tag")
        done.add(key)
    if len(done) < len(paths):
        # A lost index must not reopen an older tag under a disjoint set of jobs.
        registered = {paths[key].stem for key in done}
        for path in out_dir.glob("*-r*.json"):
            stem = re.sub(r"-a[12]$", "", path.stem)
            if re.fullmatch(r".+-(" + "|".join(ARMS) + r")-r[0-9]+", stem) and stem not in registered:
                sys.exit("existing anchoring output without index entry, check usage and choose a fresh tag")
    for key, path in paths.items():
        if key not in done:
            _check_new(path, key[1])
    print(f"{len(plan)} runs planned, {len(done)} already done in {out_dir.relative_to(REPO)}", flush=True)
    for n, (sid, arm, rep) in enumerate(plan, 1):
        if (sid, arm, rep) in done:
            continue
        print(f"[{n}/{len(plan)}] {sid} {arm} repeat {rep} ...", flush=True)
        out = paths[sid, arm, rep]
        holmes_io.write_atomic(pending, json.dumps({"scenario": sid, "arm": arm, "repeat": rep}))
        rec = run_one(known[sid], arm, out, args, env, model, admin)
        rec.update(repeat=rep, **settings)
        if not rec.get("error"):
            rec["answer_sha256"] = sha256(out.read_bytes()).hexdigest()
            if (not observation_stats.current(rec.get("before"), traffic_scope.POLL_WAIT)
                    or not _complete_output(out, arm, before=rec["before"])):
                rec["error"] = "incompatible_anchoring_output"
        runs.append(rec)
        holmes_io.write_atomic(runs_file, "".join(json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n" for r in runs))
        pending.unlink()
        stages = " + ".join(f"{s['stage']} {s.get('tokens')}" + (f" ({s['verdict']})" if s.get("verdict") else "") for s in rec["stages"])
        print(f"    {'ERROR' if rec.get('error') else 'ok'}  {stages}; {rec['wall_s']} s", flush=True)
        if rec.get("error"):
            print("Anchoring stopped. Check cluster state and usage before restarting.", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
