"""Arm 3 — code SOP + LLM: code executes the deterministic SOP steps (same collection as the rule
baseline, in parallel); the model is consulted only at three judgment points:

  J1  interpret branch evidence for an abnormal workload        -> diagnosis
  J2  interpret application-log errors / slow processing        -> diagnosis
  J3  nothing matched: accept "no fault" or investigate further -> decision
When a client shows dependency errors, code follows the SOP jump rule (client overrides, then 30-redis)
and adds that evidence before the judgment, so the model judges with both sides in view.
If a judgment returns `undetermined`, or J3 says investigate, a *bounded* free investigation runs
(the text-SOP loop on a child budget), so the code-SOP arm can still handle faults the SOP doesn't cover.
"""
from __future__ import annotations

import json

from triage import pod_images, pod_memory, redis_source
from triage.agents import (
    config_drift,
    probe_check,
    redis_auth_review,
    redis_peer,
    service_route,
    sop_steps,
    startup_recovery,
    worker_entry,
    worker_startup,
    worker_timing,
)
from triage.agents.base import Agent, AgentResult, short
from triage.agents.text_sop import initial_messages, run_tool_loop
from triage.schema import Diagnosis
from triage.tools import ReadOnlyTools

JUDGE_SYSTEM = """你是 Kubernetes 排查助手。程序已经按 SOP 执行了确定的步骤并收集了证据。
你的任务只是根据证据做判断，不能调用工具。只输出一个 JSON 对象，不要输出其他文字。

{sop}"""

DIAGNOSIS_INSTRUCTION = """请根据以上证据输出诊断 JSON，字段：status, cause_category, cause, object, evidence, unknowns。
evidence 必须原样引用上面证据里的内容。证据不足时 status 写 undetermined，并在 unknowns 里写明还缺什么。"""

_DECISION_OPTIONS = """请结合用户反馈的症状判断：如果证据已经足够定位根因，直接输出诊断 JSON（字段同上：status, cause_category, cause,
object, evidence, unknowns）；输出 {"decision": "no_fault"} 表示接受"没有故障"的结论；
输出 {"decision": "investigate", "reason": "..."} 表示症状提示还有 SOP 没覆盖的问题，需要进一步排查。"""

DECISION_INSTRUCTION = "程序未发现异常工作负载，抽查日志未见已知错误。请核对上面的基线对照。\n" + _DECISION_OPTIONS

_DEPENDENCY = "依赖检查（按 30-redis.md 收集）"


class CodeSopAgent(Agent):
    name = "code"
    uses_llm = True

    def __init__(self, llm=None, sop_extra: str | None = None, free_tool_calls: int = 8, free_model_calls: int = 6,
                 *, recover_startup: bool = False, review_redis_auth: bool = False, read_redis_peer: bool = False,
                 recover_api_service: bool = False):
        super().__init__(llm, sop_extra)
        self.free_tool_calls = free_tool_calls
        self.free_model_calls = free_model_calls
        if type(recover_startup) is not bool:
            raise TypeError("recover_startup must be a boolean")
        self.recover_startup = recover_startup
        if type(review_redis_auth) is not bool:
            raise TypeError("review_redis_auth must be a boolean")
        if type(read_redis_peer) is not bool:
            raise TypeError("read_redis_peer must be a boolean")
        if type(recover_api_service) is not bool:
            raise TypeError("recover_api_service must be a boolean")
        self.recover_api_service = recover_api_service
        self.read_redis_peer = read_redis_peer
        self.review_redis_auth = review_redis_auth or read_redis_peer

    def describe(self) -> dict:
        description = super().describe()
        if self.recover_startup:
            description["recover_startup"] = True
        if self.review_redis_auth:
            description["review_redis_auth"] = True
        if self.read_redis_peer:
            description["read_redis_peer"] = True
        if self.recover_api_service:
            description["recover_api_service"] = True
        return description

    def _diagnose(self, symptom: str, namespace: str, tools) -> AgentResult:
        if self.recover_api_service and type(tools) is ReadOnlyTools:
            with tools.watch_api_route(service_route.Review(namespace)) as review:
                return self._steps(symptom, namespace, tools, review)
        return self._steps(symptom, namespace, tools, None)

    def _steps(self, symptom: str, namespace: str, tools, review) -> AgentResult:
        trace = tools.trace
        overview = tools.overview()  # SOP step 1
        if overview.get("error") == "forbidden":
            return AgentResult(Diagnosis("undetermined", "other", "无权限读取命名空间", None,
                                         [short(overview)], [f"缺少命名空间 {namespace} 的读权限"]),
                               stop_reason="forbidden")

        if gap := sop_steps.overview_gap(overview, namespace):
            return AgentResult(Diagnosis("undetermined", "other", "缺少可用的命名空间概览", unknowns=[gap]))
        abnormal = sop_steps.find_abnormal(overview)  # 01-pod-common step 2
        if abnormal:
            ab = abnormal[0]
            evidence = sop_steps.collect_branch_evidence(tools, ab)  # step 3, parallel
            trace.add(type="sop_step", name="branch", branch=ab.branch, workload=f"{ab.kind}/{ab.name}")
            bundle = {"总览中的异常": [r for a in abnormal for r in a.reasons][:12], "分支证据": evidence}
            logs = "\n".join((evidence.get("previous_logs") or evidence.get("logs") or {}).get("lines", []))
            selected = ()
            if ab.name == sop_steps.DEPENDENCY:  # the dependency itself is abnormal: 30-redis evidence directly
                tools.trace.add(type="sop_step", name="follow_dependency")
                bundle[_DEPENDENCY] = sop_steps.follow_dependency(tools, overview)
            elif sop_steps.has_dependency_error(logs):
                if redis_auth_review.branch(ab, evidence, namespace) in ("api", "worker"):
                    selected = (ab.representative["name"],)
                bundle.update(self._dependency_bundle(tools, overview, evidence.get("workload") or {}, ab.name, selected))
            image = pod_images.diagnosis(ab, evidence, namespace) if ab.branch == "image" else None
            if image and image.status == "root_cause_found":
                bundle = {"镜像核对（归因时请逐条引用 evidence，按 object 指明故障对象）":
                          {"object": image.object, "evidence": image.evidence}, **bundle}
            memory = pod_memory.diagnosis(ab, evidence, namespace)
            if memory and ab.branch == "crash":
                bundle = {"内存核对（若归因于限制过低，请引用 OOMKilled 和对应限制）":
                          {"evidence": memory.evidence, "unknowns": memory.unknowns}, **bundle}
            proof = probe_check.evidence(ab, evidence, namespace)
            if proof:
                # Keep the exact, short citations visible before the general evidence limit.
                bundle = {"探针核对（若判定探针配置异常，须在 evidence 中逐条原样引用）": proof, **bundle}
            startup = worker_startup.evidence(ab, evidence, namespace)
            if startup:
                bundle = {"启动核对（若判定启动命令错误，须在 evidence 中逐条原样引用）": startup, **bundle}
            raw = self._judge_text(symptom, namespace, bundle, DIAGNOSIS_INSTRUCTION, tools, label="J1_branch")
            diag = Diagnosis.from_any(self._parse_judgment(raw))
            if checked := worker_startup.checked(ab, diag, startup, namespace):
                if self.recover_startup:
                    recovered = startup_recovery.recover(raw, checked, abnormal, overview, evidence, namespace)
                    if recovered:
                        answer, reason = recovered
                        trace.add(type="sop_step", name="startup_recovery", reason=reason)
                        return AgentResult(answer, notes=["startup_recovery:" + reason])
                return AgentResult(checked)
            if checked := probe_check.checked(diag, proof, namespace, workload=ab.name):
                return AgentResult(checked)
            signal = None
            if self.review_redis_auth:
                signal = redis_auth_review.branch(ab, evidence, namespace) or redis_auth_review.dependency(
                    bundle.get(_DEPENDENCY), namespace
                )
            since = len(trace.events)
            peers = None
            if signal == "api" and selected and diag.status == "undetermined":
                peers = redis_peer.collect_peers(evidence, overview, namespace)
            result = self._maybe_free(diag, symptom, namespace, tools, "分支证据不足",
                                      observe_logs=peers.observe if peers else None)
            check = pod_memory.review(result.diagnosis, memory, evidence, namespace, trace.events[since:],
                                      matches_pod=getattr(tools, "matches_pod_read", None))
            if check:
                result.diagnosis, action = check
                trace.add(type="sop_step", name="memory_review", action=action)
                result.notes.append("memory_review:" + action)
                return result
            if evidence.get("container_gap") and result.diagnosis.status in ("root_cause_found", "no_fault_found"):
                result.diagnosis = Diagnosis("undetermined", "other", "多容器异常待核实",
                                             evidence=ab.reasons[:5], unknowns=[evidence["container_gap"]])
                trace.add(type="sop_step", name="container_review", action="unbound")
                result.notes.append("container_review:unbound")
                return result
            if image:
                check = pod_images.review(result.diagnosis, image, evidence, namespace, trace.events[since:])
                if check:
                    result.diagnosis, action = check
                    trace.add(type="sop_step", name="image_review", action=action)
                    result.notes.append("image_review:" + action)
                    return result
            result = redis_auth_review.check(result, signal, tools, overview=overview, clients=selected,
                                             view=bundle.get(_DEPENDENCY) if self.review_redis_auth else None, since=since)
            if peers and peers.received:
                result = peers.review(result, tools)
            if self.read_redis_peer and signal == "api" and selected:
                return redis_peer.sample_one(result, tools, overview, evidence,
                                             observed=peers.received if peers else ())
            return result

        app = sop_steps.collect_app_logs(tools, overview, symptom=symptom)  # step 4, parallel
        if app["error_lines"]:
            # Read the workload that emitted the dependency signal, even if
            # an unrelated application error arrived first.
            ref = next(iter(app["dependency_lines"] or app["error_lines"]))
            kind, _, name = ref.partition("/")
            workload = tools.get_workload(kind.lower(), name)
            trace.add(type="sop_step", name="app_log_errors", workload=ref)
            selected = ()
            bundle = {"相关工作负载": workload}
            if ref in app["dependency_lines"]:
                bundle["触发依赖检查的日志"] = app["dependency_lines"][ref][-1]
                selected = {pod for client, pod in redis_auth_review.affected(app, overview) if client == name}
                bundle.update(self._dependency_bundle(tools, overview, workload, name, selected))
            if app["log_gaps"]:
                bundle["日志缺口"] = app["log_gaps"]
            if "worker_delay_check" in app and app["slow_lines"]:
                bundle["同时发现的慢提交"] = app["slow_lines"]
            bundle["日志中的错误"] = app["error_lines"]
            diag = self._judge_diagnosis(symptom, namespace, bundle, tools, label="J2_app_logs")
            if ("worker_delay_check" in app and diag.status == "root_cause_found"
                    and diag.cause_category == "processing_too_slow"):
                return AgentResult(Diagnosis("undetermined", "other", "worker 提交耗时待核实",
                                             unknowns=app["log_gaps"]))
            if diag.status == "no_fault_found" and (app["log_gaps"] or app["dependency_lines"]):
                reasons = list(app["log_gaps"])
                if app["dependency_lines"]:
                    reasons.append(f"{ref} 出现依赖错误，无法确认无故障")
                return AgentResult(Diagnosis("undetermined", "other", "判断与应用日志证据不一致",
                                             unknowns=reasons))
            signal = None
            if self.review_redis_auth:
                signal = redis_auth_review.application(app, overview) or redis_auth_review.dependency(
                    bundle.get(_DEPENDENCY), namespace
                )
            since = len(trace.events)
            result = self._maybe_free(diag, symptom, namespace, tools, "日志错误无法归类")
            result = worker_timing.after_free(result, tools, app, since)
            return redis_auth_review.check(result, signal, tools, overview=overview, clients=selected, app=app,
                                           view=bundle.get(_DEPENDENCY) if self.review_redis_auth else None, since=since)
        if app["slow_lines"]:  # 20-worker step 4
            ref = next(iter(app["slow_lines"]))
            kind, _, name = ref.partition("/")
            trace.add(type="sop_step", name="slow_processing", workload=ref)
            workload = tools.get_workload(kind.lower(), name)
            evidence = {"引用要求": "若能归因，请在 evidence 中单列配置原值，格式为 PROCESSING_DELAY_MS=值 或 limits.cpu=值。",
                        "样本中最短的提交耗时（整毫秒）": app["worker_min_ms"],
                        "相关工作负载": workload, "耗时异常的日志": app["slow_lines"]}
            if "worker_delay_check" in app:
                evidence["worker 各副本核对"] = app["worker_delay_check"]
            diag = self._judge_diagnosis(symptom, namespace, evidence, tools, label="J2_slow")
            if diag.status in ("root_cause_found", "no_fault_found"):
                supported = worker_timing.assess(app, workload, namespace)
                checked = worker_timing.checked(diag, supported)
                if "worker_delay_check" in app and checked.status == "root_cause_found":
                    return AgentResult(supported)
                return AgentResult(checked)
            since = len(trace.events)
            windows = worker_timing.LogWindows(app, namespace) if "worker_delay_check" in app else None
            result = self._maybe_free(diag, symptom, namespace, tools, "处理耗时异常但无法归类",
                                      observe_logs=windows.observe if windows else None)
            if windows:
                support = worker_timing.assess(app, workload, namespace)
                return worker_timing.after_free(result, tools, app, since, supported=support, windows=windows)
            return result

        trace.add(type="sop_step", name="baseline_checks")
        baseline = sop_steps.baseline_checks(tools, overview, app)
        gaps = [*baseline.get("service_unknowns", []), *app["log_gaps"]]
        entry = baseline["worker_entry"]
        if entry["state"] != "baseline":
            gaps.append(entry.get("reason", "worker 部署配置运行 Web 服务，无法确认无故障"))
        timing = baseline.get("config_timing")
        if timing:
            gaps.append(timing.get("reason", "KEY_PREFIX 与基线不一致，无法确定无故障"))
        summary = {
            **({"worker 入口核对": entry} if entry["state"] != "baseline" else {}),
            **({"前缀核对": timing} if timing else {}),
            "工作负载": overview.get("workloads"),
            "Pod": [{k: p.get(k) for k in ("name", "phase", "ready", "restarts", "created")} for p in overview.get("pods", [])],
            "日志": app["log_gaps"] or "各工作负载抽查的最近 60 行日志没有错误或重试记录",
            "各工作负载最近日志（末尾几行）": {ref: r.get("lines", [])[-4:] for ref, r in app["logs"].items()},
            "与基线的对照（01-pod-common 第 4 步）": baseline,
        }
        instruction = DECISION_INSTRUCTION
        if app["log_gaps"]:
            instruction = "程序未取得全部抽查日志，不能据此排除应用故障。\n" + _DECISION_OPTIONS
        if timing:
            instruction = ("若判断前缀漂移，需在 evidence 单列前缀核对中的 change 原文。"
                           "字段活动只能作为时间线索，无法证明进程实际加载的值。\n" + instruction)
        if entry["state"] == "web":
            instruction = ("worker 入口需要核对。若归因到启动命令，须在 evidence 中单列 citation 原文。"
                           "模板不能直接证明正在运行的进程。\n" + instruction)
        elif entry["state"] == "unknown":
            instruction = "worker 入口无法核实，请勿断言命令错误或无故障。\n" + instruction
        evidence = review.candidate(overview, baseline, gaps, summary) if review else None
        candidate = service_route.scoped(evidence, symptom)
        free_candidate = None
        if candidate:
            response = self._judge_reply(symptom, namespace, summary, instruction, tools, label="J3_decide")
            raw = response.content or ""
            verdict = service_route.decision_kind(response)
            if verdict == "investigate":
                free_candidate = candidate
            if verdict == "clear":
                return AgentResult(candidate, notes=[service_route.mark(trace, candidate, "false_clear")])
            decision = self._parse_judgment(raw)
        else:
            decision = self._judge_json(symptom, namespace, summary, instruction, tools, label="J3_decide")
        if "status" in decision and "decision" not in decision:
            diagnosis = Diagnosis.from_any(decision)
            if ("worker_delay_check" in app and diagnosis.status == "root_cause_found"
                    and diagnosis.cause_category == "processing_too_slow"):
                return AgentResult(Diagnosis("undetermined", "other", "worker 提交耗时待核实", unknowns=gaps))
            if diagnosis.status == "root_cause_found" and diagnosis.cause_category == "wrong_command":
                return AgentResult(worker_entry.diagnosis(entry, namespace, diagnosis))
            if diagnosis.status == "root_cause_found" and diagnosis.cause_category == "config_drift":
                return AgentResult(config_drift.diagnosis(timing, namespace, diagnosis))
            if diagnosis.status != "no_fault_found" or not gaps:
                since = len(trace.events)
                result = self._maybe_free(diagnosis, symptom, namespace, tools, "基线对照后仍无法确定")
                return worker_timing.after_free(result, tools, app, since)
        if decision.get("decision") == "investigate":
            trace.add(type="sop_step", name="free_investigation", reason=str(decision.get("reason", ""))[:200])
            since = len(trace.events)
            result = self._free(symptom, namespace, tools,
                              f"程序已完成 SOP 第 1、2、4 步，结果：{short(summary, 1500)}\n"
                              f"没有匹配的 SOP 分支。判断理由：{decision.get('reason', '')}\n请自行排查（只读）。",
                              free_candidate=free_candidate)
            return worker_timing.after_free(result, tools, app, since)
        if gaps:
            return AgentResult(Diagnosis("undetermined", "other", "基线或日志核对不完整", unknowns=gaps))
        if decision.get("decision") != "no_fault":
            return AgentResult(Diagnosis("undetermined", "other", "缺少明确的基线判断",
                                         unknowns=["未收到可核实的诊断或继续排查决定"]))
        checked = [f"{w['kind']}/{w['name']} {w.get('ready')}/{w.get('desired')}" for w in overview.get("workloads", [])]
        return AgentResult(Diagnosis("no_fault_found", "no_fault", "按 SOP 检查未发现故障", None,
                                     ["工作负载就绪情况：" + "; ".join(checked), "各工作负载最近日志无错误"], []))

    def _dependency_bundle(self, tools, overview, client_workload: dict, name: str, clients=()) -> dict:
        """Jump rule from 00-index / step 5: client overrides first, then the dependency (30-redis) — collected by code."""
        tools.trace.add(type="sop_step", name="follow_dependency")
        overrides = sop_steps.client_redis_overrides(client_workload, client=name, namespace=overview.get("namespace"))
        result = {}
        if overrides is None:
            overrides = "无法核实客户端容器的配置来源，不能推断是否直接赋值"
        elif len(client_workload["containers"]) > 1:
            result["客户端容器"] = f"只核对 {name} 容器。其他容器的变量不能证明该客户端覆盖了配置或密码发生轮换。"
        if clients:
            changes = {p["name"]: p[redis_source.SOURCE_FIELD] for p in overview["pods"]
                       if p.get("name") in clients and redis_source.SOURCE_FIELD in p}
            if changes:
                result["认证失败 Pod 的密码声明差异（同批概览，不能证明实际密码或轮换）"] = changes
            if not overrides:
                overrides = "模板中未查到直接赋值，Pod 实际使用的密码来源仍需单独核实"
        result["客户端是否单独覆盖了 REDIS_* 配置（00-index 跳转原则第 2 条）"] = overrides or "没有覆盖"
        result[_DEPENDENCY] = sop_steps.follow_dependency(tools, overview)
        return result

    # ---- judgment points ----
    def _judge_diagnosis(self, symptom, namespace, evidence, tools, label) -> Diagnosis:
        data = self._judge_json(symptom, namespace, evidence, DIAGNOSIS_INSTRUCTION, tools, label)
        return Diagnosis.from_any(data)

    def _judge_json(self, symptom, namespace, evidence, instruction, tools, label) -> dict:
        return self._parse_judgment(self._judge_text(symptom, namespace, evidence, instruction, tools, label))

    def _judge_text(self, symptom, namespace, evidence, instruction, tools, label) -> str:
        return self._judge_reply(symptom, namespace, evidence, instruction, tools, label).content or ""

    def _judge_reply(self, symptom, namespace, evidence, instruction, tools, label):
        messages = [
            {"role": "system", "content": JUDGE_SYSTEM.format(sop=sop_steps.sop_text(self.sop_extra))},
            {"role": "user", "content": (f"默认命名空间：{namespace}\n用户反馈的症状：{symptom}\n\n"
                                         f"程序收集的证据：\n{json.dumps(evidence, ensure_ascii=False)[:12000]}\n\n{instruction}")},
        ]
        return self.llm.chat(messages, tools.budget, tools=None, trace=tools.trace, label=label)

    @staticmethod
    def _parse_judgment(text):
        start, end = text.find("{"), text.rfind("}")
        try:
            return json.loads(text[start:end + 1]) if start >= 0 else {}
        except (ValueError, RecursionError):
            return {}

    # ---- bounded free investigation ----
    def _maybe_free(self, diag: Diagnosis, symptom, namespace, tools, why: str, *, observe_logs=None) -> AgentResult:
        if diag.status != "undetermined":
            return AgentResult(diag)
        context = (f"程序按 SOP 收集证据后的初步判断是 undetermined（{why}）。"
                   f"初步诊断：{json.dumps(diag.to_dict(), ensure_ascii=False)[:1500]}\n请补充排查（只读）。")
        return self._free(symptom, namespace, tools, context, observe_logs=observe_logs)

    def _free(self, symptom, namespace, tools, context: str, *, observe_logs=None, free_candidate=None) -> AgentResult:
        parent = tools.budget
        child = parent.child(self.free_tool_calls, self.free_model_calls)
        tools.budget = child
        try:
            messages = initial_messages(symptom, namespace, extra_context=context, sop_extra=self.sop_extra)
            first = []
            result = run_tool_loop(self.llm, tools, messages, child, tools.trace, label="free_investigation",
                                   observe_logs=observe_logs, observe_first=first.append if free_candidate else None)
            result.notes.append("free_investigation")
            if (free_candidate and result.stop_reason == "submitted" and result.diagnosis.status == "no_fault_found"
                    and child.model_calls == 1 and not child.tool_calls and not child.duplicate_calls
                    and first and service_route.submitted_clear(first[0])):
                result.diagnosis = free_candidate
                result.notes.append(service_route.mark(tools.trace, free_candidate, "immediate_submission"))
            return result
        finally:
            parent.absorb(child)
            tools.budget = parent
