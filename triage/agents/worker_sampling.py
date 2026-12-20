"""One additional log read for a worker backlog with an explicit delay on the running Pods."""

from __future__ import annotations

import re

from triage.agents import config_drift

REF = "Deployment/worker"
_REPORT = re.compile(
    r"(?:(?:worker|消费者)\s*(?:消费积压|积压|消费慢|消费延迟|处理慢|处理延迟|提交慢)"
    r"|worker (?:backlog|lag|slow commits?|processing delay|processing is slow))[。.!！]?",
    re.IGNORECASE,
)


def review(tools, overview, owner, symptom, sampled, receipts, aggregate):
    """Check the initial sample first. Reuse it when checking the last peer for supporting or contrary facts."""
    app = aggregate(sampled, receipts)
    seen = sampled.get(REF, [])
    workers = [pod for pod in overview["pods"] if owner(pod) == ("Deployment", "worker")]
    if (
        len(workers) <= len(seen)
        or not isinstance(symptom, str)
        or not _REPORT.fullmatch(symptom.strip())
        or not any("worker_delay_ms" in pod for pod in workers)
    ):
        return app

    def gap(reason):
        app["worker_delay_check"] = {"gap": reason}
        app["log_gaps"].append(f"{REF} {reason}")
        return app

    if app["error_lines"]:
        return gap("首批日志存在应用错误，不能仅凭配置确认处理延迟")
    clocks = config_drift._replicas(overview, "worker", owner)
    delay = workers[0].get("worker_delay_ms")
    if (
        len(workers) != len(seen) + 1
        or any("log_container" in p for p in workers)
        or not clocks
        or len({p.get("owner") for p in workers}) != 1
        or type(delay) is not int
        or any(p.get("phase") != "Running" or p.get("worker_delay_ms") != delay for p in workers)
    ):
        return gap("副本未完整覆盖或各副本的延迟设置不一致")
    if any(line.startswith(REF + " ") for line in app["log_gaps"]):
        return gap("首批 worker 日志不完整，无法核实处理延迟")

    if app["slow_lines"] and tools.budget.max_tool_calls - tools.budget.tool_calls < 2:
        return gap("工具额度不足以同时核对剩余副本和部署配置")
    last = workers[-1]["name"]
    tools.trace.add(type="sop_step", name="worker_delay_peer", pod=last)
    receipt = tools.get_logs(last, previous=False, tail=60)
    app = aggregate({**sampled, REF: [*seen, last]}, {**receipts, (REF, last): receipt})
    if any(line.startswith(REF + " ") for line in app["log_gaps"]):
        return gap("补查的 worker 日志不完整，无法核实处理延迟")
    if app["error_lines"]:
        return gap("补查发现应用错误，不能仅凭配置确认处理延迟")
    if app["worker_min_ms"] is None:
        return gap("抽查窗口中没有可核实的提交耗时")
    if app["worker_min_ms"] < delay:
        return gap(f"最短提交耗时约 {app['worker_min_ms']} ms，短于配置的 {delay} ms")
    app["worker_delay_check"] = {"delay_ms": delay, "replicas": len(workers)}
    return app
