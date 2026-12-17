"""Simulate a dry run at the HTTP boundary with fixed usage and no real model or credentials."""

from __future__ import annotations

import io
import json
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_dry_admission_replay import _load

LIMITS = {
    "first": "0.00042",
    "second": "0.00084",
    "during": "0.00126",
    "next": "0.00168",
    "tiny": "0.000000033",
    "cross": "0.00085",
}
ISSUES = (
    "timeout",
    "usage_missing",
    "usage_partial",
    "usage_negative",
    "usage_bool",
    "usage_float",
    "failed_ping",
)
NORMAL = ("complete", "two_reps", "mixed", "free_rate")


def _message(i, case):
    msg = {"content": "ok"}
    if i > 1 and not (case == "failed_ping" and i == 2):
        name = "ping" if i == 2 else ("overview" if i % 2 else "submit_diagnosis")
        params = (
            {"status": "undetermined"}
            if name == "submit_diagnosis"
            else ({"x": "hello"} if name == "ping" else {})
        )
        msg["tool_calls"] = [{"id": "c", "function": {"name": name, "arguments": json.dumps(params)}}]
    usage = {"prompt_tokens": 1000, "completion_tokens": 100}
    if i == 3:
        if case == "usage_missing":
            usage = {}
        elif case == "usage_partial":
            del usage["completion_tokens"]
        elif case in ("usage_negative", "usage_bool", "usage_float"):
            usage["completion_tokens"] = {"usage_negative": -1, "usage_bool": True, "usage_float": 4.9}[case]
    return {"choices": [{"message": msg}], "usage": usage}


def trial(case):
    sample = {"id": "R06", "split": "dev", "symptom": "check", "mechanism": "simulation", "answer": {}}
    mod = _load()
    env = {
        "LLM_API_KEY": "synthetic-only",
        "LLM_BASE_URL": "https://offline.invalid",
        "PRICE_INPUT_PER_M": "0.30",
        "PRICE_OUTPUT_PER_M": "1.20",
    }
    if case in ("tiny", "free_rate"):
        env["PRICE_OUTPUT_PER_M"] = env["PRICE_INPUT_PER_M"] = "0.00001" if case == "tiny" else "0"
    count = 0

    def send(req, timeout):
        nonlocal count
        assert req.full_url == "https://offline.invalid/chat/completions" and timeout > 0
        count += 1
        if case == "timeout" and count == 3:
            raise TimeoutError
        return io.BytesIO(json.dumps(_message(count, case)).encode())

    mixed = case == "mixed"
    argv = [
        "offline",
        "--scenario",
        "R06",
        "--arms",
        "text,rule" if mixed else "text",
        "--reps",
        "2" if case in ("next", "two_reps", *ISSUES) else "1",
        "--max-cost",
        LIMITS.get(case, "1"),
    ]
    with tempfile.TemporaryDirectory() as root:
        mod.REPO = Path(root)
        mod.load_dotenv = lambda: None
        mod.load_scenarios = lambda **kw: [sample]
        mod.versions = dict
        log = io.StringIO()
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(sys, "argv", argv),
            patch("triage.grader.grade", return_value={"correct": False}),
            patch("triage.llm.urllib.request.urlopen", send),
            patch("triage.llm.time.sleep", lambda n: None),
            redirect_stdout(log),
        ):
            status = mod.main()
        records = [
            json.loads(line)
            for out in Path(root).glob("results/dryrun-*.jsonl")
            for line in out.read_text(encoding="utf8").splitlines()
        ]
        bills = [json.loads(out.read_bytes()) for out in Path(root).glob("results/dryrun-*.cost.json")]
        assert "synthetic-only" not in repr((records, bills, log.getvalue()))
    assert len(bills) <= 1
    return count, status, records, bills[0] if bills else None


def collect():
    totals = {}
    for group, cases in (("limit", LIMITS), ("uncertain", ISSUES), ("control", NORMAL)):
        result = Counter()
        for case in cases:
            count, _status, records, bill = trial(case)
            result.update(
                cases=1,
                calls=count,
                diagnoses=len(records),
                ledgers=int(bool(bill)),
                initial=bill["preflight"]["attempts"] if bill else 0,
                missing=bill["unknown_attempts"] if bill else 0,
                accounted=bill["attempts"] if bill else 0,
                positive_estimate=int(bool(bill) and Decimal(bill["known_usd"]) > 0),
            )
        totals[group] = result
    return totals


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
