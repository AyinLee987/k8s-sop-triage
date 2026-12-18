"""Exercise the actual HTTP error paths and both report formats without a model or cluster."""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_dose_pairs_replay import row
from sop_matrix_report_replay import row as matrix_row

from triage import report, runner
from triage.budget import Budget
from triage.experiments import overfit
from triage.grader import grade
from triage.kube import FakeRunner
from triage.llm import LLMClient
from triage.schema import Diagnosis

INTERRUPT = (
    "timeout",
    "transport",
    "http_400",
    "http_429",
    "http_503",
    "retry_deadline",
    "retry_cap",
    "exhausted",
    "child_cap",
)
CONTROLS = ("local_cap", "local_deadline", "wrong", "recovered", "recovered_then_cap", "success")


def message(status):
    payload = {"status": status, "cause_category": "no_fault" if status == "no_fault_found" else "other"}
    call = {"id": "submit", "function": {"name": "submit_diagnosis", "arguments": json.dumps(payload)}}
    data = {
        "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        "choices": [{"message": {"tool_calls": [call]}}],
    }
    return io.BytesIO(json.dumps(data).encode())


def execute(case):
    attempts = []

    def send(request, timeout):
        assert request.full_url == "https://offline.invalid/chat/completions"
        attempts.append(timeout)
        if case == "child_cap" and len(attempts) == 1:
            choice = {"message": {"content": json.dumps({"status": "undetermined", "cause_category": "other"})}}
            return io.BytesIO(
                json.dumps(
                    {"usage": {"prompt_tokens": 10, "completion_tokens": 2}, "choices": [choice]}
                ).encode()
            )
        if case == "transport":
            raise URLError("offline")
        if case.startswith("http_"):
            raise HTTPError(request.full_url, int(case.split("_")[1]), "offline", {}, io.BytesIO())
        if case == "success" or (case == "recovered" and len(attempts) == 2):
            return message("no_fault_found")
        if case == "wrong":
            return message("root_cause_found")
        if case == "recovered_then_cap" and len(attempts) == 2:
            data = {
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "choices": [{"message": {"content": "continue"}}],
            }
            return io.BytesIO(json.dumps(data).encode())
        raise TimeoutError

    retries = int(
        case in ("retry_deadline", "retry_cap", "child_cap", "exhausted", "recovered", "recovered_then_cap")
    )
    limit = {"local_cap": 0, "retry_cap": 1, "child_cap": 2, "recovered_then_cap": 2}.get(case, 4)
    seconds = {"local_deadline": 0, "retry_deadline": 2}.get(case, 60)
    client = LLMClient("https://offline.invalid", "synthetic", model="offline", max_retries=retries)
    budget = Budget(max_model_calls=limit, total_seconds=seconds)
    from fake_cluster import NS, FakeCluster

    env = FakeCluster("image")
    with patch("triage.llm.urllib.request.urlopen", send), patch("triage.llm.time.sleep", lambda *_: None):
        record = runner.diagnose_once(
            "code" if case == "child_cap" else "text",
            client,
            FakeRunner(env.handle),
            NS,
            "check",
            "",
            1,
            2,
            budget_factory=lambda: budget,
        )
    record["grade"] = grade(Diagnosis.from_any(record["diagnosis"]), {"status": "no_fault_found"})
    assert len(attempts) == record["budget"]["model_calls"]
    return record


def trial(case):
    record = execute(case)
    fields = {
        k: record[k]
        for k in (
            "stop_reason",
            "budget",
            "grade",
            "diagnosis",
            "cost_usd",
            "usage",
            "cost_incomplete",
            "unreported_model_calls",
        )
        if k in record
    }
    rows = [matrix_row(), matrix_row(rep=2, **fields)]
    rendered = report.render(rows)
    pair = overfit.render_dose_report([row(0, True), row(10, False, **fields)])
    return {
        "stop": record["stop_reason"],
        "sent": record["budget"]["model_calls"],
        "missing": record.get("unreported_model_calls", 0),
        "known": record["cost_usd"],
        "grade": record["grade"]["correct"],
        "excluded": report._exclusion(record),
        "one_valid": "1/1" in report._cell(rows),
        "mechanism_failed": "| auth | dev | 1 | 0/1 |" in rendered,
        "regression": any(line.startswith("- code") and " / example" in line for line in pair.splitlines()),
        "disclosed": "费用不完整" in rendered,
    }


def collect():
    return {case: trial(case) for case in (*INTERRUPT, *CONTROLS)}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, ensure_ascii=True))
