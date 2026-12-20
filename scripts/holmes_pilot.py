"""Pilot: inject one scenario, ask HolmesGPT the scenario's symptom, save its answer + cost, reset.

  python scripts/holmes_pilot.py R06 [--model deepseek-flash] [--max-steps 25]

HolmesGPT runs with the read-only diagnoser kubeconfig and holmes/config.yaml (Kubernetes tools only).
The API key goes to HolmesGPT through the environment, never on the command line.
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

from triage import (  # noqa: E402
    boutique_noise,
    coach_experiment,
    holmes_io,
    lifecycle,
    log_precision,
    log_status_run,
    pilot_status,
    prompt_frame,
    remediate,
    scenario_selection,
    traffic_scope,
    v4_inputs,
)
from triage.kube import KubectlRunner  # noqa: E402
from triage.lifecycle import (  # noqa: E402
    EnvironmentError_,
    StepLog,
    load_noises,
    load_scenarios,
    make_lifecycle,
)
from triage.runner import cfg, load_dotenv, path_cfg  # noqa: E402

HOLMES = os.environ.get("HOLMES_BIN", "holmes")
OUT = REPO / "results" / "holmes_pilot"

# The default since 2026-11-17 (see scripts/holmes_loop.py, which uses the same words): the agent is told this is a real
# production incident and to judge from evidence only. Without it the agent reasons about "what a test would inject".
PROD_FRAME = ("这是线上生产环境里正在发生的真实故障，不是演练、测试或练习题，没有“出题人”，也没有预设的标准答案。"
              "只根据你在这个集群里实际观察到的证据下结论；不要推测“可能被注入了什么故障”，也不要因为某种原因更常见就选它。"
              "如果两个解释都说得通而你无法区分，就把两个都写出来，并说明还缺什么证据。\n\n")
# Online Boutique scenarios: diagnosis only, with the same user-side numbers the fix-and-verify loop gives in its first
# round, and the root causes repeated in a JSON block so that grading does not depend on reading free text.
FORMAT = """回答的最后必须是一个 ```json 代码块，格式如下（root_causes 写你认为的全部根因）：
```json
{"root_causes": [{"object": "<服务或对象>", "cause": "<原因>"}], "explanation": "<一两句话>"}
```"""


# ---- the third bank's prompt (docs/V3.md). Three changes, decided 2026-11-24 after the anchoring experiment and the
# trajectory analysis of the hedged answers (docs/ANCHORING-pilot.md, docs/HEDGING-analysis.md):
#   1. HolmesGPT's own "general_instructions" and "style_guide" blocks are switched off (ENABLED_PROMPTS) and replaced by
#      holmes/prompts/system-v3.md: the same text except the lines that ask to hedge anything not observed directly.
#   2. PROD_FRAME loses "if two explanations fit and you cannot tell them apart, write both": commit when the evidence
#      separates the explanations, say "cannot tell" only when it does not, and name what would separate them.
#   3. The coverage check (arm m2 of the anchoring experiment: list the symptoms first, then explain every one with an
#      estimate of how much of it each cause accounts for) and a structured answer with mechanism and confidence.
PROD_FRAME_V3 = ("这是线上生产环境里正在发生的真实故障，不是演练、测试或练习题，没有“出题人”，也没有预设的标准答案。"
                 "只根据你在这个集群里实际观察到的证据下结论，不要推测“可能被注入了什么故障”，也不要只因为某种原因更常见就选它。"
                 "证据支持一个解释、并且和其它解释矛盾时，就把它写成结论，并给出把握程度；只有在你能拿到的数据下几种解释预测的现象完全一样时，"
                 "才写分不开，并说明哪条观察能把它们区分开。\n\n")
CHECK_STEPS = """排查分两步做，顺序不能反：先整理发现，再下诊断。

第一步：只整理发现，不下结论。把观察到的异常整理成一张症状清单，至少包括：每一类用户请求（按接口分）现在的耗时或错误率、它健康时的水平、它调用了哪些下游各几次；以及各个 Pod 上看到的异常（限流、探针失败、重启、配置和上一版不一致等）。这一步不要写任何原因。

第二步：根据这张清单做诊断。下结论之前逐条核对：清单里的每一条症状由哪个原因解释、经过怎样的路径、证据是什么，这个原因能解释这条症状的多大一部分（例如多出来的毫秒数里它占多少），要写出估算。只要有一条症状没有被解释，或者只被解释了一部分，就把它标成“未解释”并继续排查，直到每一条都有证据支撑的解释，或者你确认在现有权限下已经查不下去。"""
FORMAT_V3 = """回答的最后必须是一个 ```json 代码块，格式如下（没有内容的字段写空数组）：
```json
{"root_causes": [{"object": "<命名空间/类型/名字>", "mechanism": "<network | cpu | config | app | unknown>", "cause": "<原因>", "confidence": "<high | medium | low>", "evidence": ["<支持这个结论的关键观察，带数字>"], "explains": "<它解释了哪些症状、大约多大一部分>", "alternatives": [{"mechanism": "<另一种排除不了的机制>", "why_not_ruled_out": "<为什么排除不了>", "would_separate": "<哪条观察能把两者分开>"}]}],
 "not_causes": [{"object": "<查过并排除的对象或改动>", "why": "<依据>"}],
 "unexplained": ["<还没有被任何根因解释的症状>"],
 "explanation": "<一两句话>"}
```
要求：
- root_causes 只写你判断为原因的对象，每个独立的原因写一条；被别的原因拖累、自身没有问题的对象不写进来。
- mechanism 写你判断最可能的那一种，把握不大就把 confidence 写低。只有在你能拿到的数据下几种机制预测的现象完全一样时才写 unknown，并在 alternatives 里写出候选和能把它们分开的观察。
- 先找到的原因，没有被证据推翻，就不要因为又找到了别的原因而删掉；在 explains 里写清各自解释了多少。"""
# Fourth bank (docs/V4.md): on the third bank's pilot the v3 format's not_causes list took in a real but smaller cause
# (frontend's CPU limit next to a network delay twice as "not the main cause"). Every cause with an effect now goes into
# root_causes with a role; not_causes is for what was checked and has no effect at all.
FORMAT_V4 = """回答的最后必须是一个 ```json 代码块，格式如下（没有内容的字段写空数组）：
```json
{"root_causes": [{"object": "<命名空间/类型/名字>", "role": "<primary | secondary>", "mechanism": "<network | cpu | config | app | unknown>", "cause": "<原因>", "confidence": "<high | medium | low>", "evidence": ["<支持这个结论的关键观察，带数字>"], "explains": "<它解释了哪些症状、大约占多少>", "alternatives": [{"mechanism": "<另一种排除不了的机制>", "why_not_ruled_out": "<为什么排除不了>", "would_separate": "<哪条观察能把两者分开>"}]}],
 "not_causes": [{"object": "<查过、并确认对这次症状没有任何影响的对象或改动>", "why": "<依据>"}],
 "unexplained": ["<还没有被任何根因解释的症状>"],
 "explanation": "<一两句话>"}
```
要求：
- 对这次症状有影响的原因都写进 root_causes，每个独立的原因写一条：影响最大的标 primary，影响小但确实存在的标 secondary，并在 explains 里写清各自大约占多少。不要因为一个原因的影响小，就把它放进 not_causes。
- not_causes 只写查过、并确认对这次症状没有任何影响的对象或改动；被别的原因拖累、自身没有问题的对象也写在这里。
- mechanism 写你判断最可能的那一种，把握不大就把 confidence 写低。只有在你能拿到的数据下几种机制预测的现象完全一样时才写 unknown，并在 alternatives 里写出候选和能把它们分开的观察。
- 先找到的原因，没有被证据推翻，就不要因为又找到了别的原因而删掉。"""
SYSTEM_V3 = REPO / "holmes" / "prompts" / "system-v3.md"
# every HolmesGPT prompt component except the two replaced ones (and TodoWrite, which is off by default anyway)
ENABLED_PROMPTS_V3 = ("files,time_skills,intro,ask_user,toolset_instructions,permission_errors,cluster_name,scoped_namespaces,"
                      "conversation_link,system_prompt_additions")


def prompt_version(sc: dict, requested: str = "auto") -> str:
    """auto: the third bank gets the v3 prompt, the fourth the v4 prompt, everything else the prompt it was built with."""
    return prompt_frame.version(sc, requested)


def _require_learning_prompt(sc: dict, requested: str, flag: str) -> None:
    """Shared pilot/batch preflight. A prompt override cannot opt other banks into the experiment."""
    if (sc.get("app") != "boutique" or str(sc.get("bank")) != "4" or sc.get("pool") != "learn"
            or sc.get("split") == "holdout" or prompt_version(sc, requested) != "v4"):
        sys.exit(f"{flag} requires a V4 Boutique learning scenario and the v4 prompt")


def require_endpoint_feedback(sc: dict, requested: str) -> None:
    _require_learning_prompt(sc, requested, "--endpoint-feedback")


def require_cart_feedback(sc: dict, requested: str) -> None:
    _require_learning_prompt(sc, requested, "--cart-feedback")


def require_coach_feedback(sc: dict, requested: str, flag: str = "--coach-feedback") -> None:
    _require_learning_prompt(sc, requested, flag)


def require_log_assertions(sc: dict, requested: str) -> None:
    _require_learning_prompt(sc, requested, "--log-assertions")


def require_route_counts(sc: dict, requested: str, *, compact: bool = False) -> None:
    _require_learning_prompt(sc, requested, "--slow-checkout-count" if compact else "--route-counts")


def holmes_overrides(version: str) -> tuple[dict, list[str]]:
    """Environment and `holmes ask` arguments for a prompt version. v2: none (HolmesGPT's own system prompt)."""
    if version not in ("v3", "v4"):
        return {}, []
    return {"ENABLED_PROMPTS": ENABLED_PROMPTS_V3}, ["--system-prompt-additions", SYSTEM_V3.read_text(encoding="utf-8")]


def build_prompt(sc: dict, ns: str, frame: str, first_obs: dict | None, version: str = "v2") -> str:
    if version in ("v3", "v4"):
        prefix = PROD_FRAME_V3 if frame == "prod" else ""
        return (prefix + f"命名空间 {ns} 里出了问题。用户反馈：{sc['symptom']}\n"
                f"监控看到的用户侧情况：{remediate.describe(first_obs, checkout=True)}\n\n"
                f"请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n{CHECK_STEPS}\n\n"
                + (FORMAT_V4 if version == "v4" else FORMAT_V3))
    head = (PROD_FRAME if frame == "prod" else "") + f"命名空间 {ns} 里出了问题。用户反馈：{sc['symptom']}\n"
    if first_obs is None:   # the lab application: no user-side measurement
        return head + "请排查根因。"
    return (head + f"监控看到的用户侧情况：{remediate.describe(first_obs)}\n\n"
            f"请排查根因。你只有只读权限；这次只需要定位原因，不需要提出或执行修复。\n\n{FORMAT}")


class _EnvironmentFailure(EnvironmentError_):
    def __init__(self, stage, error):
        super().__init__(str(error))
        self.stage = stage


def _phase(stage, operation, *args):
    try:
        return operation(*args)
    except EnvironmentError_ as exc:
        raise _EnvironmentFailure(stage, exc) from exc


def _inputs_match(expected, sc, noises):
    """Use the same in-memory definitions and on-disk files as the lifecycle, without a new draw."""
    if expected is None:
        return True
    if not v4_inputs.valid_digest(expected) or lifecycle.AMBIENT_MANIFEST != lifecycle.REPO / lifecycle.AMBIENT_FILE:
        return False
    try:
        sid = sc["id"]
        draw = [n["id"] for n in noises]
        binding = v4_inputs.capture(lifecycle.REPO, {sid: sc}, [sid], ",".join(draw) or "none", noises)
        return v4_inputs.job(binding, sid, draw) == expected
    except (KeyError, TypeError, ValueError):
        return False


def _status_launcher(env):
    if HOLMES != "holmes" or env.get("USE_LEGACY_KUBERNETES_LOGS", "false").strip().lower() not in ("false", "0"):
        sys.exit("--log-source-status requires the standard CLI and Python Kubernetes log tool")
    command = [sys.executable, "-I", "-B", str(REPO / "scripts" / "holmes_log_status.py")]
    # Probe the same isolated import path before fault injection. Do not pass the pilot API key.
    keys = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "HOME",
            "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "LC_ALL", "USE_LEGACY_KUBERNETES_LOGS"}
    probe = {k: v for k, v in env.items() if k.upper() in keys}
    probe.update(LITELLM_LOCAL_MODEL_COST_MAP="True", LITELLM_TELEMETRY="False",
                 AWS_EC2_METADATA_DISABLED="true", OTEL_SDK_DISABLED="true", DO_NOT_TRACK="1")
    try:
        subprocess.run([*command, "--preflight"], env=probe, timeout=90, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        sys.exit("--log-source-status requires the pinned Holmes CLI and reader bindings in the isolated interpreter")
    return command


def main() -> int:
    ap = argparse.ArgumentParser(allow_abbrev=False)
    ap.add_argument("scenario")
    ap.add_argument("--model", default=None)
    ap.add_argument("--log-window-ms", action="store_true", help="opt in to the pinned absolute-time log experiment")
    feedback = ap.add_mutually_exclusive_group()
    feedback.add_argument("--log-source-status", action="store_true",
                          help="opt in to next-turn log reader notes for one V4 Boutique learning case")
    feedback.add_argument("--log-feedback", action="store_true", help="opt in to hints for invalid log arguments")
    feedback.add_argument("--endpoint-feedback", action="store_true", help="opt in to EndpointSlice hints on V4 learning runs")
    feedback.add_argument("--cart-feedback", action="store_true", help="opt in to cart log hints on V4 learning runs")
    feedback.add_argument("--coach-feedback", dest="coach_mode", action="store_const",
                          const=coach_experiment.feedback.MODE, help="opt in to tool error hints on V4 learning runs")
    feedback.add_argument("--coach-feedback-v2", dest="coach_mode", action="store_const",
                          const=coach_experiment.feedback.ARGUMENT_MODE, help="also flag unquoted query values")
    counts_group = ap.add_mutually_exclusive_group()
    counts_group.add_argument("--route-counts", action="store_true", help="include frontend route counts for V4 learning only")
    counts_group.add_argument("--slow-checkout-count", action="store_true",
                              help="include only the count of checkouts taking at least 180 ms for V4 learning")
    ap.add_argument("--log-assertions", action="store_true", help="request visible-log assertions for V4 learning only")
    ap.add_argument("--max-steps", type=int, default=25)
    ap.add_argument("--noise", default="", help="none, random (first repeat), or comma-separated compatible noise ids")
    ap.add_argument("--skills", help="comma-separated skill directories relative to the repo; an explicit empty "
                    "value clears inherited CUSTOM_SKILL_PATHS, omission preserves it")
    ap.add_argument("--frame", default="prod", choices=["prod", "none"], help="prod (default) = say this is a real production incident; none = the bare prompt")
    ap.add_argument("--metrics", action="store_true", help="also give the agent the boutique_pod_metrics tool (holmes/toolsets-metrics.yaml): "
                    "CPU usage, CPU throttling, memory and pod network counters from the kubelet")
    ap.add_argument("--allow-test", action="store_true", help="allow holdout or bank 3+ test scenarios after method selection")
    ap.add_argument("--prompt", default="auto", choices=["auto", "v2", "v3", "v4"],
                    help="auto (default) = v4 for the fourth bank, v3 for the third, v2 otherwise; see docs/V3.md, docs/V4.md")
    ap.add_argument("--out", default=None, help="where to write HolmesGPT's JSON answer (default: results/holmes_pilot/<id>-<time>.json)")
    ap.add_argument("--sample-dir", type=Path, help="save a separate local Boutique sample summary after reset")
    ap.add_argument("--v4-input-sha256", help=argparse.SUPPRESS)
    args = ap.parse_args()
    load_dotenv()
    ns = cfg("NAMESPACE", "tiktok-k8s-lab")
    model = args.model or cfg("LLM_MODEL", "deepseek-flash")
    try:
        catalog = load_scenarios(split="all", source="all")
        sc = scenario_selection.select(catalog, [args.scenario])[args.scenario]
        delay = traffic_scope.investigation_delay(sc)
    except ValueError as error:
        ap.error(str(error))
    if args.log_source_status:
        _require_learning_prompt(sc, args.prompt, "--log-source-status")
        if args.log_window_ms:
            ap.error("--log-source-status cannot be combined with --log-window-ms")
    if args.endpoint_feedback:
        require_endpoint_feedback(sc, args.prompt)
        from triage import endpoint_feedback
    if args.cart_feedback:
        require_cart_feedback(sc, args.prompt)
        from triage import cart_feedback
    if args.coach_mode:
        coach_flag = "--coach-feedback-v2" if args.coach_mode == coach_experiment.feedback.ARGUMENT_MODE else "--coach-feedback"
        require_coach_feedback(sc, args.prompt, coach_flag)

    route_mode = None
    if args.route_counts or args.slow_checkout_count:
        require_route_counts(sc, args.prompt, compact=args.slow_checkout_count)
        from triage import route_prompt

        route_mode = route_prompt.COMPACT_MODE if args.slow_checkout_count else route_prompt.MODE
    if args.log_assertions:
        require_log_assertions(sc, args.prompt)
        from triage import log_assertions

    if sc.get("split") == "holdout" and not args.allow_test:
        sys.exit(f"refusing holdout scenario {args.scenario} without --allow-test")
    if int(sc.get("bank") or 0) >= 3 and sc.get("pool") == "test" and not args.allow_test:
        sys.exit(f"refusing {args.scenario}: the third bank's test scenarios are not run until the method is fixed (--allow-test)")
    noises = []
    if args.noise not in ("", "none"):
        try:
            catalog = load_noises()
            choices = boutique_noise.choose(
                args.noise, args.scenario, 1, catalog, boutique=sc.get("app") == "boutique"
            )
        except ValueError as exc:
            ap.error(str(exc))
        by_id = {n["id"]: n for n in catalog}
        noises = [by_id[name] for name in choices]
    if not _inputs_match(args.v4_input_sha256, sc, noises):
        ap.error("cannot verify selected V4 inputs before setup")
    admin = KubectlRunner(kubeconfig=path_cfg("ADMIN_KUBECONFIG"), context=cfg("ADMIN_CONTEXT"))
    lc = make_lifecycle(sc, admin, ns, cfg("LAB_K8S_DIR"))
    ns = lc.ns  # boutique scenarios live in their own namespace
    log = StepLog()
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    json_out = Path(args.out) if args.out else OUT / f"{args.scenario}-{stamp}.json"
    json_out.parent.mkdir(parents=True, exist_ok=True)
    if json_out.exists() or json_out.is_symlink():
        sys.exit("output already exists; choose a new --out")
    env = {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}
    env.update({
        "KUBECONFIG": path_cfg("DIAG_KUBECONFIG", ".local/diag.kubeconfig"),
        "OPENAI_API_KEY": cfg("LLM_API_KEY"),
        "OPENAI_API_BASE": cfg("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/v1",
        # LiteLLM still needs the egress proxy to reach the model API; kubectl does not (local cluster).
        "HTTPS_PROXY": os.environ.get("HTTPS_PROXY", ""),
        "NO_PROXY": os.environ.get("NO_PROXY", os.environ.get("no_proxy", "")) + ",127.0.0.1,localhost",
        # HolmesGPT runs tools under `ulimit -v`; the default crashes the Go kubectl binary at startup.
        # 1536 MB is the value HolmesGPT's own CI settled on (.github/workflows/eval-benchmarks.yaml).
        "TOOL_MEMORY_LIMIT_MB": "1536",
    })
    if args.skills is not None:
        dirs = [str(REPO / d) for d in args.skills.split(",") if d]
        missing = [d for d in dirs if not Path(d).is_dir()]
        if missing:
            sys.exit(f"skill directories not found: {missing}")
        if dirs:
            env["CUSTOM_SKILL_PATHS"] = ",".join(dirs)
        else:
            env.pop("CUSTOM_SKILL_PATHS", None)
    launcher = [HOLMES]
    with_feedback = args.log_feedback or args.endpoint_feedback or args.cart_feedback or bool(args.coach_mode)
    if args.log_source_status:
        launcher = _status_launcher(env)
    elif args.log_window_ms or with_feedback:
        option = "--log-feedback" if args.log_feedback else "--log-window-ms"
        if args.cart_feedback:
            option = "--cart-feedback"
        if args.coach_mode:
            option = coach_flag
        if args.endpoint_feedback and not args.log_window_ms:
            option = "--endpoint-feedback"
            if HOLMES != "holmes":
                sys.exit(f"{option} requires the standard CLI")
        elif HOLMES != "holmes" or env.get("USE_LEGACY_KUBERNETES_LOGS", "false").strip().lower() not in ("false", "0"):
            sys.exit(f"{option} requires the standard CLI and Python Kubernetes log tool")
        try:
            if args.log_window_ms:
                log_precision.installed_root()
            if with_feedback:
                from triage import log_feedback

                log_feedback.installed_root()
        except (ImportError, ValueError, OSError):
            sys.exit(f"{option} requires the pinned Holmes package in the pilot interpreter")
        script = "holmes_log_feedback.py" if with_feedback else "holmes_log_ms.py"
        launcher = [sys.executable, "-I", str(REPO / "scripts" / script)]
        if with_feedback and args.log_window_ms:
            launcher.append("--with-window-ms")
        if args.endpoint_feedback:
            launcher.append("--with-endpoint-feedback")
        if args.cart_feedback:
            launcher.append("--with-cart-feedback")
        if args.coach_mode:
            launcher.append("--with-" + coach_flag.removeprefix("--"))
    toolsets = REPO / "holmes" / "toolsets-metrics.yaml"
    if args.metrics:
        token_file = os.environ.get("METRICS_TOKEN_FILE") or str(REPO / ".local" / "metrics.token")
        if not Path(token_file).is_file():
            sys.exit(f"--metrics needs the metrics token ({token_file}); the laptop entry script mints it")
        env["METRICS_TOKEN_FILE"] = token_file
    else:
        env.pop("METRICS_TOKEN_FILE", None)   # without the flag the agent's tools cannot reach the kubelet
    _phase("health", lc.verify_healthy, log)
    try:
        _phase("injection", lc.inject, sc, log, noises)
    except Exception:
        _phase("reset", lc.reset, sc, log, noises)  # never leave noise or a half-applied fault behind
        raise
    started = time.monotonic()
    sample = counts = None
    try:
        _phase("confirmation", lc.confirm, sc, log)
        first_obs = None
        if sc.get("app") == "boutique":
            if delay:
                # Delayed investigations use the last few minutes before the question.
                print(f"waiting {delay:.0f}s before the investigation starts", flush=True)
                time.sleep(delay)
                since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 150))
                window = {"min_seconds": 15, "max_seconds": 90, "span_from_since": True}
            else:
                since = lc.confirm_since
                window = {"min_seconds": 45, "max_seconds": 120}
            if args.sample_dir is not None:
                from triage import sample_match
            if route_mode:
                first_obs, sample, counts = route_prompt.observe(
                    lc, since, keep_sample=args.sample_dir is not None, **window
                )
                if args.slow_checkout_count:
                    try:
                        counts = route_prompt.compact(first_obs, counts)
                    except Exception:  # noqa: BLE001 - optional counts must not trigger another observation
                        counts = None
            elif args.sample_dir is not None:
                first_obs, sample = sample_match.observe(lc, since, **window)
            else:
                first_obs = remediate.observe(lc, since, **window)
        version = prompt_version(sc, args.prompt)
        if version in ("v3", "v4") and first_obs is None:
            sys.exit(f"the {version} prompt is for Online Boutique scenarios")
        prompt = build_prompt(sc, ns, args.frame, first_obs, version)
        if args.log_assertions:
            prompt += "\n\n" + log_assertions.INSTRUCTION
        if route_mode:
            prompt += "\n\n" + route_prompt.section(first_obs, counts, mode=route_mode)
        extra_env, extra_args = holmes_overrides(version)
        env.update(extra_env)
        cmd = [*launcher, "ask", prompt, "--model", f"openai/{model}", "--config", str(REPO / "holmes" / "config.yaml"),
               "--max-steps", str(args.max_steps), "--no-interactive", "--no-echo", "--log-costs",
               *extra_args]
        if args.metrics:
            cmd += ["--custom-toolsets", str(toolsets)]
        if not _inputs_match(args.v4_input_sha256, sc, noises):
            sys.exit("V4 inputs changed before the investigation")
        data = holmes_io.run_cli(cmd, env, json_out)
        child_inputs = v4_inputs.RECEIPT in data
        data.pop(v4_inputs.RECEIPT, None)
        if args.endpoint_feedback:
            data["endpoint_feedback_mode"] = endpoint_feedback.MODE
        if args.cart_feedback:
            data["cart_feedback_mode"] = cart_feedback.MODE
        # The parent assigns the mode. A child cannot supply its own receipt.
        child_declared = coach_experiment.MODE in data
        bad_status = log_status_run.MODE in data or (log_status_run.SUMMARY in data) != args.log_source_status
        if args.log_source_status:
            data[log_status_run.MODE] = log_status_run.VALUE
            bad_status = bad_status or not log_status_run.valid(data)
        if args.coach_mode:
            data[coach_experiment.MODE] = args.coach_mode
        if args.log_feedback:
            data["log_feedback_mode"] = log_feedback.MODE
        if args.log_assertions:
            data["log_assertion_mode"] = log_assertions.MODE
        if route_mode:
            data["route_count_mode"] = route_mode
            data["route_counts"] = counts
        failure = data.get("error")
        if failure:
            if failure != "existing_output":
                data["holmes_exit"] = data["exit"]
                holmes_io.write_atomic(json_out, json.dumps(data, allow_nan=False))
            print(f"Holmes failed ({failure}). Check usage before retrying.", file=sys.stderr)
            return 124 if failure == "holmes_timeout" else 1
        data.update({"prompt": prompt, "frame": args.frame, "before": first_obs, "metrics": args.metrics,
                     "prompt_version": version})
        if args.log_window_ms:
            data["log_window_mode"] = log_precision.MODE
        error, _ = coach_experiment.check(data, args.coach_mode)
        if child_declared:
            error = "unexpected_coach_feedback_mode"
        if bad_status:
            error = "unexpected_log_source_status"
        bare = prompt_frame.expected(args.frame, version)
        if prompt_frame.RECEIPT in data:
            error = "unexpected_prompt_frame"
        elif bare:
            data[prompt_frame.RECEIPT] = bare
            if not prompt_frame.matches(data, bare):
                error = "unexpected_prompt_frame"
        if not error:
            if child_inputs or not _inputs_match(args.v4_input_sha256, sc, noises):
                error = "unexpected_v4_inputs"
            elif args.v4_input_sha256 is not None:
                data[v4_inputs.RECEIPT] = args.v4_input_sha256
        if error:
            # Keep the paid attempt and usage for inspection. Never print or grade it as a success.
            data["error"] = error
        holmes_io.write_atomic(json_out, json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False))
        if data.get("error"):
            label = {"unexpected_prompt_frame": "prompt frame", "unexpected_v4_inputs": "V4 inputs",
                     "unexpected_log_source_status": "log source status"}.get(
                error, "coach feedback"
            )
            print(f"Cannot verify {label}. Check the saved attempt before retrying.", file=sys.stderr)
            return 1
    finally:
        elapsed = time.monotonic() - started
        _phase("reset", lc.reset, sc, log, noises)
        print(f"diagnosis wall time {elapsed:.0f}s")
    print(data["result"][-6000:])
    if args.sample_dir is not None:
        # A failed reset step can be logged even when the final health check passes.
        # The optional summary must never turn a saved answer into a retry.
        available = sample is not None and all(e["ok"] for e in log.entries if e["phase"] == "reset")
        if available:
            try:
                sample_match.publish(args.sample_dir, data, sample)
            except Exception:  # noqa: BLE001 - discard potentially sensitive details of this optional step
                available = False
        if not available:
            print("Sample summary unavailable.", file=sys.stderr)
    print("answer saved to", json_out)
    # The optional local preview must not turn a saved, reset investigation into a failed pilot.
    expected = sc.get("answer")
    if isinstance(expected, dict) and "object" in expected and isinstance(expected.get("cause_category"), str):
        try:
            target = json.dumps(expected["object"], ensure_ascii=False, allow_nan=False)
            print("expected:", target, expected["cause_category"])
        except (TypeError, ValueError, RecursionError, OSError):
            pass
    return 0


def cli() -> int:
    try:
        return main()
    except _EnvironmentFailure as exc:
        print(f"Environment check failed during {exc.stage}. Verify cluster state and usage.", file=sys.stderr)
        return pilot_status.CODES[exc.stage]


if __name__ == "__main__":
    sys.exit(cli())
