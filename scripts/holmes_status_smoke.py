"""Exercise real Typer ask, tool dispatch and history serialization on local replies only."""

from __future__ import annotations

import io
import json
import os
import sys
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace as Box
from unittest.mock import patch

from scripts import holmes_log_status as cli
from scripts import holmes_pilot as pilot
from triage import drift_prompt, log_status_run
from triage.redecision import require


def run():
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    root = cli.installed_root()
    import holmes.main as entry
    from holmes.core.llm import LLM, ContextWindowUsage
    from holmes.core.tool_calling_llm import ToolCallingLLM
    from holmes.core.tools import ToolsetStatusEnum
    from holmes.core.tools_utils.tool_executor import ToolExecutor
    from holmes.plugins import prompts
    from litellm.types.utils import ModelResponse

    from scripts.holmes_log_ms import load_logs

    logs = load_logs(root)
    with patch.object(sys, "argv", ["holmes", "--preflight"]), patch.object(entry, "app") as execute:
        require(cli.main() == 0 and not execute.called)
    pods = ("frontend-synthetic-a", "frontend-synthetic-b")
    marker = drift_prompt._READER_GUIDE

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            fixed = cls(2025, 1, 1, 0, 2, tzinfo=UTC)
            return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)

    class Model(LLM):
        def __init__(self):
            self.model = "openai/local-test"
            self.inputs = []

        def count_tokens(self, messages, **kwargs):
            return ContextWindowUsage(**dict.fromkeys(ContextWindowUsage.model_fields, 10))

        def get_context_window_size(self):
            return 1000000

        def get_maximum_output_token(self):
            return 1024

        def completion(self, *, messages, **kwargs):
            self.inputs.append(deepcopy(messages))
            turn = len(self.inputs)
            if turn <= len(pods):
                args = {
                    "namespace": "boutique",
                    "pod_name": pods[turn - 1],
                    "start_time": "2025-01-01T00:00:00.000Z",
                    "end_time": "2025-01-01T00:00:01.000Z",
                    "limit": 20,
                }
                fn = {"name": "fetch_pod_logs", "arguments": json.dumps(args)}
                message = {
                    "role": "assistant",
                    "tool_calls": [{"id": f"q{turn}", "type": "function", "function": fn}],
                }
            else:
                message = {"role": "assistant", "content": "done"}
            return ModelResponse(
                model=self.model,
                choices=[
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if "tool_calls" in message else "stop",
                    }
                ],
            )

    options_env, extra_args = pilot.holmes_overrides("v4")
    prompt = pilot.build_prompt(
        {"symptom": "部分购物车请求失败。"},
        "boutique",
        "prod",
        {"observation_error": "unavailable"},
        "v4",
    )

    def exercise(active, sequence):
        model = Model()
        reads = []
        saved = []

        def command(cmd, **kwargs):
            old = "--previous" in cmd
            pod = cmd[2]
            require(
                cmd
                == [
                    "kubectl",
                    "logs",
                    pod,
                    "-n",
                    "boutique",
                    "--all-containers=true",
                    "--timestamps=true",
                    "--prefix=true",
                ]
                + (["--previous"] if old else [])
            )
            case = sequence[pods.index(pod)]
            reads.append((pod, old))
            if case == "failed" and old:
                return Box(returncode=1, stdout="private diagnostic string")
            label = "log-shipper" if case == "helper" or (old and case == "split") else "server"
            stamp = "2025-01-01T00:00:00." + ("250" if old and case != "overlap" else "750") + "Z"
            return Box(returncode=0, stdout=f"[pod/{pod}/{label}] {stamp} {stamp} request=r-17 event=retry\n")

        def create(**kw):
            tools = logs.KubernetesLogsToolset()
            tools.status = ToolsetStatusEnum.ENABLED
            return ToolCallingLLM(ToolExecutor([tools]), 3, model, None, tracer=kw["tracer"])

        cfg = Box(create_toolcalling_llm=create, get_skill_catalog=lambda: None)
        options = [
            "holmes",
            "ask",
            prompt,
            *extra_args,
            "--model",
            model.model,
            "--no-interactive",
            "--no-echo",
            "--json-output-file",
            "synthetic.json",
        ]
        with (
            patch.dict(os.environ, options_env),
            patch.object(sys, "argv", options),
            patch.object(sys, "stdin", io.StringIO()),
            patch.object(entry.Config, "load_from_file", return_value=cfg),
            patch.object(entry, "enable_disk_token_store"),
            patch.object(entry, "init_logging", return_value=Box(print=lambda *a, **k: None)),
            patch.object(entry, "handle_result"),
            patch.object(entry, "write_json_file", side_effect=lambda _, data: saved.append(data)),
            patch.object(prompts, "datetime", Clock),
            patch.object(logs, "datetime", Clock),
            patch.object(logs.KubernetesLogsToolset, "health_check", return_value=(True, "")),
            patch.object(
                logs,
                "subprocess",
                Box(run=command, STDOUT=-2, PIPE=-1, DEVNULL=-3, TimeoutExpired=TimeoutError),
            ),
        ):
            try:
                (cli.main if active else entry.run)()
            except SystemExit as stop:
                require(stop.code == 0)
        require(sorted(reads) == [(p, v) for p in pods for v in (False, True)])
        require(len(saved) == 1 and len(model.inputs) == 3 and len(saved[0]["tool_calls"]) == 2)
        require("private diagnostic string" not in json.dumps([saved, model.inputs]))
        require(saved[0]["result"] == "done" and marker not in json.dumps(saved, ensure_ascii=False))
        system, user = model.inputs[0]
        require(system["role"] == "system" and extra_args[1].strip() in system["content"])
        require(user["role"] == "user" and prompt in user["content"] and pilot.FORMAT_V4 in prompt)
        require("2025-01-01 00:02:00+00:00" in user["content"])
        return model.inputs, saved[0]

    details = {
        "split": "容器标签不同",
        "failed": "前一容器读取失败",
        "overlap": "筛选前有 1 对，本页有 1 对",
        "helper": None,
    }
    sizes = []
    for sequence in (("split", "failed"), ("failed", "split"), ("overlap", "helper")):
        start = len(sizes)
        before, plain = exercise(False, sequence)
        after, observed = exercise(True, sequence)
        require(before[0] == after[0] and plain["messages"] == observed["messages"])
        for left, right in zip(plain["tool_calls"], observed["tool_calls"], strict=True):
            # A real invocation records its own elapsed time even under the fixture log clock.
            for call in (left, right):
                elapsed = call["result"].pop("elapsed_seconds")
                require(type(elapsed) in (int, float) and elapsed >= 0)
            require(left == right)
        for turn, case in enumerate(sequence, 1):
            require(before[turn][:-1] == after[turn][:-1])
            old = before[turn][-1]
            new = after[turn][-1]
            require(old["tool_call_id"] == new["tool_call_id"] == f"q{turn}")
            original = old["content"]
            shown = new["content"]
            if details[case] is None:
                require(old == new)
                continue
            require(shown.startswith(original) and shown.count(marker) == 1 and details[case] in shown)
            require(f"第 {turn} 轮 #{turn}。" in shown)
            sizes.append(len(shown[len(original) :].encode()))
        require(not log_status_run.FIELDS.intersection(plain))
        require(log_status_run.valid(observed))
        added = sizes[start:]
        require(
            observed[log_status_run.SUMMARY]
            == {"notes": len(added), "turns": len(added), "bytes": sum(added)}
        )
    return {"tool_calls_per_arm": 6, "reads_per_arm": 12, "added_bytes": sizes, "live_calls": 0}


if __name__ == "__main__":
    print(json.dumps(run()))
