"""Check the cited cells of the original eight slow-window tables, without asking a model."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from scripts import slow_window_handoff as lab
from scripts import slow_window_outcomes as records
from triage import decision_log_columns, tool_evidence
from triage.redecision import require


def ticket():
    return {
        "namespace": "boutique",
        "start_time": lab.retained.pinned._at(0),
        "end_time": lab.retained.pinned._at(lab.END),
        "columns": [
            {"headers": ["完成请求总数（发出号）"], "filter": lab.ALL, "stage": "available"},
            {
                "headers": [
                    "其中耗时 ≥180 毫秒（发出号）",
                    "耗时 ≥ 180 毫秒（发出号）",
                    "其中耗时 ≥ 180 毫秒（发出号）",
                ],
                "filter": lab.SLOW,
                "stage": "available",
            },
        ],
    }


def batch(api, key):
    snaps = lab._make(key)
    calls = []
    replies = {}
    blocks = {}
    for n, (i, slow) in enumerate(lab.ORDER, 1):
        pod = lab.PODS[i]
        page = lab._read(api, snaps[pod], pod, slow)
        blocks[n] = f"#{n} fetch_pod_logs\n" + page
        args, status, data = page.split("\n", 2)
        cid = f"response-{n}"
        name = "fetch_pod_logs"
        require(status == "success")
        calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": args}})
        identity = json.dumps({"tool_name": name, "tool_call_id": cid})
        content = (
            tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META + identity + "\n" + data
        )
        replies[n] = {"role": "tool", "name": name, "tool_call_id": cid, "content": content}
    text = "\n\n".join([lab.HANDOFF] + [blocks[n] for n in lab.ARRIVE]) + "\n"
    require(lab.hashes({key: text})[key] == lab.FROZEN[key])
    return [{"role": "assistant", "tool_calls": calls}, *(replies[n] for n in lab.ARRIVE)]


def run(api):
    counts = Counter()
    drafts = records.answers()
    for key in lab.CASES:
        history = batch(api, key)
        truth = lab.truth(key)
        matched = lab.truth(key, timed=False)
        for label in (key + "1", key + "2"):
            draft = drafts[label][0]
            result = decision_log_columns.review(history, draft, ticket())
            require(
                decision_log_columns.review([history[0], *reversed(history[1:])], draft, ticket()) == result
            )
            counts.update(tables=1)
            if result["state"] != "checked":
                counts[result["reason"]] += 1
                continue
            values = records._first(draft)
            counts.update(checked=1, unknown_rows=len(result["unverified_rows"]))
            seen = set()
            for cell in result["cells"]:
                n = cell["issued"]
                require(n not in seen and draft[slice(*cell["citation_span"])] == f"#{n}")
                seen.add(n)
                require(cell["available"] == truth[n] and cell["matched"] == matched[n])
                require(draft[slice(*cell["number_span"])] == str(values[n][0]) and len(values[n]) == 1)
                counts[cell["check"]] += 1
                if truth[n] == matched[n]:
                    require(cell["stage"] == "both" and cell["check"] == "as_requested")
                    counts["same_value"] += 1
                else:
                    require(cell["check"] == "other_stage" and values[n][0] == matched[n])
                    counts[f"wrong_{n}"] += 1
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(lab.retained.pinned._load(args.source)), sort_keys=True))
