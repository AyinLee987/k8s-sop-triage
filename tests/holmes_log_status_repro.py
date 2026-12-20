"""Exercise the installed method pair on pinned definitions without importing the external CLI."""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from types import FunctionType, ModuleType
from unittest.mock import patch

from scripts import holmes_log_status as cli
from scripts import log_overlap_stream as lab
from triage.redecision import require


def _module(root, key, raw, names):
    module = ModuleType("holmes." + key[:-3].replace("/", "."))
    module.__file__ = str(root.resolve() / "holmes" / key)
    code = compile(raw, module.__file__, "exec", dont_inherit=True)
    for name in names:
        parts = name.split(".")
        host = module
        if len(parts) == 2:
            host = vars(module).setdefault(parts[0], type(parts[0], (), {}))
        setattr(host, parts[-1], FunctionType(cli._definition(code, *parts), vars(module)))
    return module


def modules(root):
    files = cli.verified(root)
    entry = _module(root, cli._MAIN, files[cli._MAIN], ("ask", "run"))
    stream = _module(
        root,
        cli._STREAM,
        files[cli._STREAM],
        ["ToolCallingLLM." + k for k in ("call_stream", "_call_stream", "_invoke_llm_tool_call")],
    )
    logs = _module(
        root,
        cli._LOGS,
        files[cli._LOGS],
        ["filter_logs"]
        + [
            "KubernetesLogsToolset." + k
            for k in ("fetch_pod_logs", "_fetch_kubectl_logs", "_parse_kubectl_logs")
        ],
    )
    limiter = _module(root, cli._LIMIT, files[cli._LIMIT], ("compact_if_necessary",))
    stream.compact_if_necessary = limiter.compact_if_necessary
    # Only defaults used by the local harness. No CLI parser, credentials or tool initialization.
    stream.ToolCallingLLM._call_stream.__defaults__ = (None, None, False, None, None, None, None, None, 0, 0)
    return entry, stream, logs, limiter


def installed(root, program, exchange, case):
    entry, stream, logs, limiter = modules(root)
    original = stream.ToolCallingLLM._call_stream
    fetch = logs.KubernetesLogsToolset.fetch_pod_logs
    load = lab.loop._load

    def harness(program, status):
        env = load(program, status)
        vars(stream).update(env)
        stream._call_stream = stream.ToolCallingLLM._call_stream
        return vars(stream)

    def backend(method, *, window_bounds, **kwargs):
        require(window_bounds and not any(kwargs.values()))
        # Reuse the synthetic clock, models, and two local reader fixtures.
        for k, v in method.__globals__.items():
            if not k.startswith("__") and k != "filter_logs":
                setattr(logs, k, v)
        # Some formatting helpers use that same clock and annotation namespace.
        return logs.KubernetesLogsToolset.fetch_pod_logs

    with (
        cli._bind(root, entry, stream, logs, limiter),
        patch.object(lab.loop, "_load", harness),
        patch.object(cli.log_delivery, "observe", backend),
    ):
        require(stream.ToolCallingLLM._call_stream is not original)
        require(logs.KubernetesLogsToolset.fetch_pod_logs is not fetch)
        result = lab._drive(root, program, exchange, case, True)
    require(stream.ToolCallingLLM._call_stream is original)
    require(logs.KubernetesLogsToolset.fetch_pod_logs is fetch)
    return result


def run(root):
    require(os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] == "True")
    require(all(version(k) == v for k, v in lab.loop._VERSIONS.items()))
    counts, stats = Counter(), Counter()
    exchange = lab.context.exchange(lab.context.bind(cli.verified(root)[cli._LIMIT]), counts)
    plain = lab.loop._compile(root, False)
    for case in lab._cases().values():
        before = lab._drive(root, plain, exchange, case, False)
        after = installed(root, plain, exchange, case)
        lab._check(before, after, case, stats)
        stats.update(pairs=1, calls_per_arm=len(after.results))
    require(counts["limits"] == 6 * stats["pairs"])
    return {**stats, "limiter": counts, "live_calls": 0}


if __name__ == "__main__":
    print(json.dumps(run(Path(sys.argv[1])), sort_keys=True))
