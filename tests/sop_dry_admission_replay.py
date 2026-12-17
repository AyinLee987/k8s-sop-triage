"""Verify preflight admission against a fake model in an isolated output directory."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import tempfile
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from triage.llm import ChatResult, FakeLLM

INVALID = {
    "unknown_scenario": ["--scenario", "R06,UNKNOWN"],
    "empty_scenario": ["--scenario", ""],
    "duplicate_scenario": ["--scenario", "R06,R06"],
    "unknown_arm": ["--arms", "unknown"],
    "duplicate_arm": ["--arms", "text,text"],
    "empty_arm": ["--arms", ""],
    "zero_reps": ["--reps", "0"],
    "negative_reps": ["--reps", "-1"],
    "negative_limit": ["--max-cost", "-1"],
    "nan_limit": ["--max-cost", "nan"],
    "infinite_limit": ["--max-cost", "inf"],
}
RATES = {"negative": "-2", "nan": "nan", "infinite": "inf", "invalid": "oops"}
FREE = ("rule", "rule_no_key", "rule_zero", "mixed_zero", "model_zero")
PAID = ("code", "text", "mixed")


def _load():
    file = Path.cwd() / "scripts" / "dry_run_llm.py"
    spec = importlib.util.spec_from_file_location("dry_model_test", file)
    target = importlib.util.module_from_spec(spec)
    with patch.object(sys, "path", sys.path.copy()):
        spec.loader.exec_module(target)
    return target


def trial(case):
    sample = {"id": "R06", "split": "dev", "symptom": "check", "mechanism": "simulation", "answer": {}}
    mod = _load()
    ping = ChatResult("", [{"id": "c", "name": "ping", "arguments": {"x": "hello"}}])
    reply = ChatResult("", [{"id": "s", "name": "submit_diagnosis", "arguments": {"status": "undetermined"}}])
    fake = FakeLLM([ChatResult("ok"), ping, *([reply] * 5)])
    clients = []

    def make(**kwargs):
        clients.append(True)
        return fake

    env = {"LLM_API_KEY": "stub", "PRICE_INPUT_PER_M": RATES.get(case, "0.3"), "PRICE_OUTPUT_PER_M": "1.2"}
    if case == "rule_no_key":
        del env["LLM_API_KEY"]
    arm = (
        "rule"
        if case.startswith("rule")
        else ("rule,text" if case.startswith("mixed") else ("code" if case == "code" else "text"))
    )
    args = {"--scenario": "R06", "--arms": arm}
    if case in INVALID:
        name, value = INVALID[case]
        args[name] = value
    argv = ["offline", *(piece for pair in args.items() for piece in pair)]
    if case.endswith("_zero"):
        argv.extend(["--max-cost", "0"])
    with tempfile.TemporaryDirectory() as root:
        mod.REPO = Path(root)
        mod.load_dotenv = lambda: None
        mod.load_scenarios = lambda **kw: [sample]
        mod.versions = dict
        mod.LLMClient = make
        with (
            patch.dict("os.environ", env, clear=True),
            patch.object(sys, "argv", argv),
            patch("triage.grader.grade", return_value={"correct": False}),
            patch("urllib.request.urlopen", side_effect=AssertionError("no HTTP")),
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            try:
                code = mod.main()
            except SystemExit as e:
                code = e.code
            except (ValueError, KeyError):
                code = 99
        records = [
            json.loads(line)
            for out in Path(root).glob("results/dryrun-*.jsonl")
            for line in out.read_text(encoding="utf8").splitlines()
        ]
    return {
        "cases": 1,
        "rejected": int(code != 0),
        "raised": int(code == 99),
        "clients": len(clients),
        "calls": len(fake.seen),
        "rule": sum(row["arm"] == "rule" for row in records),
        "model": sum(row["arm"] != "rule" for row in records),
    }


def collect():
    result = {}
    for group, cases in (("arguments", INVALID), ("rates", RATES), ("free", FREE), ("paid", PAID)):
        stats = Counter()
        for case in cases:
            stats.update(trial(case))
        result[group] = stats
    return result


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
