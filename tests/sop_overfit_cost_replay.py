"""Exercise both dose paths using local mock HTTP, Kubernetes and reset operations."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
from argparse import Namespace
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from fake_cluster import NS, SCENARIO_STATE, FakeCluster

from triage import kube, llm, runner
from triage.experiments import overfit
from triage.lifecycle import EnvironmentError_

LIMITS = {"zero": 0, "first": 0.00042, "inside": 0.00042, "across": 0.00126, "tiny": 0.000000033}
CASES = (*LIMITS, "unknown", "retry", "mixed", "normal", "rule", "no_calls")
GOOD = {"status": "no_fault_found", "cause_category": "no_fault", "cause": "simulation"}


class _Lifecycle:
    def __init__(self, reset_failure):
        self.started = self.resets = 0
        self.failure = reset_failure

    def verify_healthy(self, _log):
        pass

    def precheck(self, _scenario, _log):
        pass

    def inject(self, _scenario, _log):
        self.started += 1
        return "2026-11-20T10:01:00Z"

    def confirm(self, _scenario, _log):
        pass

    def reset(self, _scenario, _log):
        self.resets += 1
        if self.failure:
            raise EnvironmentError_("synthetic reset failure")


def trial(backend, kind, *, reset_failure=False, extra_env=None, options=None, reply=None):
    dataset = [{"id": "sim", "split": "dev", "answer": GOOD, "symptom": "test"}]
    lc = _Lifecycle(reset_failure)
    transport = kube.FakeRunner(FakeCluster("healthy").handle)
    requests = 0
    env = {
        "LLM_BASE_URL": "https://offline.invalid",
        "LLM_API_KEY": "synthetic-cost-test",
        "NAMESPACE": NS,
        "PRICE_INPUT_PER_M": "0.30",
        "PRICE_OUTPUT_PER_M": "1.20",
    }
    if kind == "tiny":
        env["PRICE_INPUT_PER_M"] = env["PRICE_OUTPUT_PER_M"] = "0.00001"
    if kind == "no_calls":
        env["BUDGET_MAX_MODEL_CALLS"] = "0"
    env.update(extra_env or {})

    def send(req, timeout):
        nonlocal requests
        assert req.full_url == "https://offline.invalid/chat/completions" and timeout > 0
        requests += 1
        if reply is not None:
            return io.BytesIO(reply)
        if kind == "retry" and requests == 1:
            raise TimeoutError
        usage = {"prompt_tokens": 1000, "completion_tokens": 100}
        if kind == "unknown" and requests == 1:
            usage.pop("prompt_tokens")
        step = kind == "inside" and requests == 1
        call = {
            "id": str(requests),
            "function": {
                "name": "overview" if step else "submit_diagnosis",
                "arguments": json.dumps({} if step else GOOD),
            },
        }
        return io.BytesIO(
            json.dumps({"choices": [{"message": {"tool_calls": [call]}}], "usage": usage}).encode()
        )

    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        file = root / "study.jsonl"
        args = Namespace(
            backend=backend,
            doses="0,1",
            arms={"rule": "rule", "mixed": "text,rule"}.get(kind, "text"),
            reps=2,
            sets="dev",
            kinds=None,
            seed=7,
            finalize=False,
            out=str(file),
            max_cost=LIMITS.get(kind, 5),
        )
        vars(args).update(options or {})
        stack.enter_context(patch.dict(os.environ, env, clear=True))
        stack.enter_context(patch.dict(SCENARIO_STATE, sim="healthy"))
        stack.enter_context(patch.object(overfit, "_scenarios", return_value=dataset))
        stack.enter_context(
            patch.object(overfit, "dose_extras", return_value={0: (None, []), 1: ("example", ["x"])})
        )
        stack.enter_context(patch.object(runner, "load_dotenv"))
        stack.enter_context(patch.object(runner, "versions", return_value={}))
        stack.enter_context(patch.object(runner, "_diag_kubeconfig", return_value="not-a-file"))
        lifecycle = stack.enter_context(patch.object(runner, "lifecycle", return_value=lc))
        stack.enter_context(patch.object(kube, "KubectlRunner", return_value=transport))
        stack.enter_context(patch.object(llm.urllib.request, "urlopen", side_effect=send))
        stack.enter_context(patch.object(llm.time, "sleep", return_value=None))
        client = stack.enter_context(patch.object(llm, "LLMClient", wraps=llm.LLMClient))
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                result = overfit.run(args)
            except (ValueError, AttributeError, TypeError, KeyError, RecursionError, OverflowError):
                # Count the archived pre-fix path without printing or persisting a payload.
                if reply is None:
                    raise
                result = -1
        records = [json.loads(s) for s in file.read_text(encoding="utf8").splitlines()] if file.exists() else []
        ledgers = [json.loads(p.read_bytes()) for p in root.glob("*.cost.json")]
        assert len(ledgers) <= 1 and lc.started == lc.resets
        if reply is not None:
            assert "private-protocol-marker" not in str((records, ledgers, out.getvalue()))
            return {
                "status": result,
                "sent": requests,
                "records": len(records),
                "resets": lc.resets,
                "reported_reset_failures": sum(bool(r.get("reset_failure")) for r in records),
                "protocol": sum(r.get("stop_reason") == "model_invalid_response" for r in records),
                "unknown": ledgers[0]["unknown_attempts"],
                "known": ledgers[0]["known_usd"],
                "blocked": ledgers[0]["blocked_by"],
            }
        if ledgers:
            ids = {r["study"] for r in records}
            assert len(ids) == 1 and (root / f"{file.name}.{ids.pop()}.cost.json").exists()
            assert ledgers[0]["preflight"]["attempts"] == 0
            assert ledgers[0]["attempts"] == sum(r["budget"]["model_calls"] for r in records)
            assert all(r["backend"] == backend for r in records)
        assert "synthetic-cost-test" not in str((records, ledgers, out.getvalue()))
        return {
            "status": result,
            "sent": requests,
            "clients": client.call_count,
            "lifecycle": lifecycle.call_count,
            "injections": lc.started,
            "resets": lc.resets,
            "records": len(records),
            "unknown": sum(r.get("unreported_model_calls", 0) for r in records),
            "stopped": sum((r.get("diagnosis") or {}).get("status") == "budget_exhausted" for r in records),
            "bills": len(ledgers),
            "billed": ledgers[0]["attempts"] if ledgers else 0,
            "unpriced": ledgers[0]["unknown_attempts"] if ledgers else 0,
            "known": ledgers[0]["known_usd"] if ledgers else None,
        }


def collect():
    return {backend: {k: trial(backend, k) for k in CASES} for backend in ("fake", "real")}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
