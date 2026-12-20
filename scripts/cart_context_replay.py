"""Exercise the real, uncompressed Holmes limiter and its Pydantic output in the pinned stream."""

from __future__ import annotations

import argparse
import ast
import json
import logging
import os
import time
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from scripts import cart_read_stream as stream
from triage import cart_read_pair, holmes_io
from triage.redecision import require

_DIGEST = "19a0d543e25372015a6c8a8eddb16e5c9721b8f5976d66cab9db337f3102de8f"


def bind(raw):
    """Use the original fields and constructor. No telemetry, summarizer, or live token accounting."""
    require(sha256(raw).hexdigest() == _DIGEST)
    from pydantic import BaseModel

    class Stats(BaseModel):
        total_tokens: int = 0

    names = ("ContextWindowLimiterOutput", "compact_if_necessary")
    tree = ast.parse(raw)
    tree.body = [n for n in tree.body if getattr(n, "name", None) in names]
    require(tuple(n.name for n in tree.body) == names)
    tree.body[1].decorator_list = []
    env = {
        "BaseModel": BaseModel,
        "RequestStats": Stats,
        "ContextWindowUsage": Stats,
        "StreamMessage": Any,
        "LLM": Any,
        "Optional": Optional,
        "Any": Any,
        "time": time,
        "logging": logging,
        "ENABLE_CONVERSATION_HISTORY_COMPACTION": True,
        "get_context_window_compaction_threshold_pct": lambda: 80,
    }
    code = compile(tree, "pinned-context", "exec", dont_inherit=True)
    exec(code, env)  # noqa: S102 - two definitions from the SHA-256 pinned source only
    env["ContextWindowLimiterOutput"].model_rebuild(_types_namespace=env)
    model = SimpleNamespace(
        count_tokens=lambda **kw: Stats(total_tokens=20),
        get_context_window_size=lambda: 1000000,
        get_maximum_output_token=lambda: 512,
    )

    def limit(*, messages, tools, **kw):
        return env["compact_if_necessary"](llm=model, messages=messages, tools=tools)

    return limit


def exchange(limit, counts):
    class Exchange(stream._Exchange):
        def compact(self, *, messages, **kw):
            self.compacted = False
            before = deepcopy(messages)
            result = limit(messages=messages, **kw)
            require(result.conversation_history_compacted is False)
            require(holmes_io._same_json(before, messages) and holmes_io._same_json(before, result.messages))
            counts["limits"] += 1
            if messages:
                counts["nonempty"] += 1
                counts["new_lists"] += int(result.messages is not messages)
                counts["new_dicts"] += int(
                    all(x is not y for x, y in zip(result.messages, messages, strict=True))
                )
            return result

    return Exchange


def check_unchanged(left, right):
    require(json.dumps(left.results, allow_nan=False) == json.dumps(right.results, allow_nan=False))
    for field in ("history", "counted", "outputs", "inputs", "reads"):
        require(holmes_io._same_json(getattr(left, field), getattr(right, field)))


def run(source, limiter):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    program = stream.loop._compile(source, False)
    stats = Counter()
    actual = exchange(bind(limiter.read_bytes()), stats)
    for case in stream.lab.CASES.values():
        require(stream.compare(source, program, case) > 0)
        plain = stream.drive(source, program, case, None, "normal")
        reference = stream.drive(source, program, case, None, "normal", exchange=actual)
        with cart_read_pair.Followup() as owner:
            trial = stream.drive(source, program, case, owner, "normal", exchange=actual)
            require(owner._state == "closed")
        check_unchanged(plain, reference)
        check_unchanged(reference, trial)
        stats["cases"] += 1
    require(stats["new_lists"] == stats["new_dicts"] == stats["nonempty"] == 4 * stats["cases"])
    return {**stats, "fixture_delivered": stats["cases"], "unadapted_delivered": 0, "live_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--limiter", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.source, args.limiter), sort_keys=True))
