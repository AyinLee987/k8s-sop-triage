"""Freeze paired first-handoff materials. Only the opt-in copy may supply a definition."""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

from scripts import slow_window_columns as replay
from scripts import slow_window_handoff as lab
from triage import drift_prompt, tool_evidence
from triage.redecision import digest, require

FROZEN = {
    "A1": "bb1ab902e84c27fab3ffe9e54dc4679a7083c5d0b981abb73fca977d3bc46beb",
    "A2": "66c8b4bc2214020d8e5868133182977b9ae9de81752bf33b3f626648a7a31494",
    "B1": "0eab9e30a0c42f09234fe5a1f812438fd8ed1ee121b438d21817530e3f4f0c2a",
    "B2": "40d14e74c962e4b396cbc816d3732cab81331a2e6e6a97f6b96ffed9d74578ab",
    "C1": "6055f3a6a9393e819e0e601d809759dc7c39fd80af9ea234e385fed06aebbd36",
    "C2": "bb89c9da50afc468fd7dab66e6dbbddf13caa9bc34d9fb9d2dc184faab958815",
    "D1": "80e99c29cea11a1dd27c19e84acadb300da833e265815b481023e593fb09f0bd",
    "D2": "5a7c5b9b7003892286c72867b27ac1de4a4f16f513411ff2db1f2bf1f03af468",
}


def assignment():
    first = set(random.Random(1026).sample(list(lab.CASES), 2))
    return {k: 1 if k in first else 2 for k in lab.CASES}


def _render(history):
    issued = {call["id"]: i for i, call in enumerate(history[0]["tool_calls"], 1)}
    chunks = [lab.HANDOFF]
    for page in history[1:]:
        n = issued[page["tool_call_id"]]
        args = history[0]["tool_calls"][n - 1]["function"]["arguments"]
        raw = page["content"]
        require(raw.startswith(tool_evidence._ECHO + args + tool_evidence._END + tool_evidence._META))
        data = raw.split(tool_evidence._META, 1)[1].split("\n", 1)[1]
        chunks.append(f"#{n} fetch_pod_logs\n" + args + "\nsuccess\n" + data)
    return "\n\n".join(chunks) + "\n"


def pair(history, key):
    before = digest(history)
    require(drift_prompt._prepare(history, 1024, verified=True) is None)
    ready = drift_prompt._prepare(history, 1024, verified=True, log_count_guide=True)
    require(ready and ready["through_turn"] == 1)
    copy = ready["messages"]
    suffix = "\n\n" + drift_prompt._COUNT_GUIDE + lab.log_budget_review._HINT
    require(copy[:-1] == history[:-1] and history[-1]["tool_call_id"] == history[0]["tool_calls"][1]["id"])
    require(copy[-1] == {**history[-1], "content": history[-1]["content"] + suffix})
    original, edited = map(_render, (history, copy))
    require(lab.hashes({key: original})[key] == lab.FROZEN[key])
    require(edited == original[:-1] + suffix + "\n" and digest(history) == before)
    return original, edited


def materials(api):
    texts = {}
    for key, which in assignment().items():
        plain, with_guide = pair(replay.batch(api, key), key)
        for i in (1, 2):
            texts[key + str(i)] = with_guide if i == which else plain
    require(lab.hashes(texts) == FROZEN)
    return texts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    ticket = materials(lab.retained.pinned._load(args.source))
    if args.output:
        args.output.mkdir()
        for label, text in ticket.items():
            with (args.output / (label + ".txt")).open("xb") as f:
                f.write(text.encode())
    print(json.dumps({"explanation": assignment(), "sha256": lab.hashes(ticket)}, sort_keys=True))
