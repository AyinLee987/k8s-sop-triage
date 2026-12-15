"""Repeat the blind annotation comparison on synthetic text. No model calls or external data.

The direct reader saw the stated observation. The extraction reader saw only
the sentences. Replay its predicates through the same tool envelope and review
checks used for an instrumented report. Neither reader saw the reference labels.
"""

from __future__ import annotations

import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from experiments.log_sample.claim_replay import substitute
from experiments.log_sample.denial_baseline import screen_only
from triage import holmes_io, log_assertions
from triage.trajectory import review

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures"
BANKS = ("visible_claims", "visible_holdout")
PREDICATES = ("http_500", "http_5xx", "paired_errors")


def cases():
    result = {}
    for bank in BANKS:
        records = holmes_io.parse_json((FIXTURES / f"{bank}.json").read_bytes())
        for item in records:
            text = item["why"]
            key = sha256(("synthetic_why_1|" + text).encode()).hexdigest()[:9]
            if key in result or type(item["conflicts"]) is not bool:
                raise ValueError("ambiguous reference case")
            result[key] = {"bank": bank, "why": text, "conflicts": item["conflicts"]}
    return dict(sorted(result.items()))


def inputs():
    return {key: item["why"] for key, item in cases().items()}


def _observation():
    pod = "frontend-example-012"
    cid = "synthetic-page"
    arguments = {"namespace": "boutique", "pod_name": pod, "limit": 2, "start_time": -60}
    request = {
        "http.req.id": "synthetic",
        "session": "synthetic",
        "http.req.method": "GET",
        "http.req.path": "/",
    }
    rows = [
        {
            **request,
            "message": "request error",
            "severity": "error",
            "error": "request failed",
            "timestamp": "2026-01-02T12:00:00.010Z",
        },
        {
            **request,
            "message": "request complete",
            "http.resp.status": 500,
            "http.resp.took_ms": 10,
            "timestamp": "2026-01-02T12:00:00.011Z",
        },
    ]
    bar = "=" * 80
    content = "\n".join(
        [
            *map(json.dumps, rows),
            bar,
            "LOG QUERY METADATA",
            bar,
            f"- Pod: {pod}",
            "- Namespace: boutique",
            "Total logs found before filtering: 2",
            "Display: Showing all 2 logs",
            bar,
        ]
    )
    tool = "fetch_pod_logs"
    return {
        "result": "",
        "messages": [
            {
                "role": "assistant",
                "tool_calls": [{"id": cid, "function": {"name": tool, "arguments": json.dumps(arguments)}}],
            },
            {"role": "tool", "tool_call_id": cid, "content": content},
            {"role": "assistant", "content": ""},
        ],
        "tool_calls": [{"tool_name": tool, "tool_call_id": cid, "result": {"status": "success"}}],
    }


def evaluate(answers):
    scenarios = cases()
    if set(scenarios) != set(answers):
        raise ValueError("mismatched annotation tickets")
    counts = {
        bank: {k: Counter() for k in ("simple", "expanded", "extracted", "direct", "both")} for bank in BANKS
    }
    by_measure = {bank: Counter() for bank in BANKS}
    errors = {bank: [] for bank in BANKS}
    template = _observation()
    for key, case in scenarios.items():
        reply = answers[key]
        if (
            not isinstance(reply, dict)
            or set(reply) != {"direct", "structure"}
            or reply["direct"] not in ("conflict", "skip")
            or reply["structure"] not in (*PREDICATES, "skip")
        ):
            raise ValueError("invalid annotation reply")
        label = reply["structure"]
        bank = case["bank"]
        by_measure[bank][label] += 1
        text = case["why"]
        original = review(substitute(template, text))
        simple = any(f["code"] == "visible_log_conflict" for f in original["findings"])
        expanded = bool(screen_only(text)) or simple
        if label != "skip":
            text += f" [[log:none:{label}:all_visible]]"
        trial = substitute(template, text)
        trial.update(prompt_version="v4", log_assertion_mode=log_assertions.MODE)
        note = log_assertions.inspect(trial, review(trial))
        (item,) = note["items"]
        if item["state"] not in ("refuted", "missing"):
            raise ValueError("unexpected status under the known observation")
        extracted = item["state"] == "refuted"
        direct = reply["direct"] == "conflict"
        if extracted != case["conflicts"] or direct != case["conflicts"]:
            errors[bank].append(key)
        for name, hit in (
            ("simple", simple),
            ("expanded", expanded),
            ("extracted", extracted),
            ("direct", direct),
            ("both", direct and extracted),
        ):
            key_name = ("tp" if hit else "fn") if case["conflicts"] else ("fp" if hit else "tn")
            counts[bank][name][key_name] += 1
    return {
        "setting": "synthetic_same_request_get_home_500_error",
        "matrices": {
            bank: {name: {k: row[k] for k in ("tp", "fn", "fp", "tn")} for name, row in data.items()}
            for bank, data in counts.items()
        },
        "extracted_predicates": by_measure,
        "disputed_tickets": errors,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(holmes_io.read_response(FIXTURES / "visible_annotations.json")), indent=2))
