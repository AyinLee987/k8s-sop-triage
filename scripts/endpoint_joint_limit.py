"""Check inline evidence at the single-tool limit, without making model calls or following file links."""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import logging
import os
import time
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

from scripts import endpoint_joint_dispatch as fixture
from scripts import endpoint_joint_sizes as layouts
from scripts import paged_query_controls as paged
from scripts import query_argument_controls as runner
from triage import endpoint_progress
from triage.redecision import require

_MODEL = "openai/deepseek-flash"
_WINDOW = 200_000
_LIMITER = "core/tools_utils/tool_context_window_limiter.py"
_HASHES = {
    _LIMITER: "c018c3914fa71f5fc9f5a20f33cbff66b1842fa362db02087c9f10c399cae415",
    "core/llm.py": "c9e8202a53a0b0396c2f6dbeba271bd3175cad6db11ada38ae44821e6bb7a777",
    "common/env_vars.py": "fefe5191f66e5980cc7ceb05dd7ba419d2a87a4195a9457f1edaaf49db5ed84a",
}


def _read(source, name):
    path = source / "holmes" / name
    require(path.resolve() == path.absolute() and path.is_file())
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == _HASHES[name])
    return ast.parse(raw)


def _load(source, api, tokenizer):
    # Only plain text. Actual counter and threshold code, no providers, telemetry,
    # transformers or filesystem reads from any returned message.
    saved, dropped = [], []

    def save(**kwargs):
        saved.append(kwargs["content"])
        return "/synthetic/only.json"

    env = {
        "litellm": tokenizer,
        "time": time,
        "logging": logging,
        "ContextWindowUsage": SimpleNamespace,
        "StructuredToolResultStatus": api.structured_type.model_fields["status"].annotation,
        "load_bool": lambda _, default: default,
        "save_large_result": save,
        "sentry_helper": SimpleNamespace(
            capture_toolcall_contains_too_many_tokens=lambda *a: dropped.append(True)
        ),
    }
    defaults = _read(source, "common/env_vars.py")
    for name in ("TOOL_MAX_ALLOCATED_CONTEXT_WINDOW_PCT", "TOOL_MAX_ALLOCATED_CONTEXT_WINDOW_TOKENS"):
        (setting,) = [
            node
            for node in defaults.body
            if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == name
        ]
        env[name] = ast.literal_eval(setting.value.args[0].args[1])
    llm = _read(source, "core/llm.py")
    limit = _read(source, _LIMITER)
    for tree, path in (
        (llm, "LLM.get_max_token_count_for_single_tool"),
        (llm, "DefaultLLM.count_tokens"),
        (limit, "spill_oversized_tool_result"),
    ):
        node = tree
        for part in path.split("."):
            (node,) = [n for n in node.body if getattr(n, "name", None) == part]
        node.decorator_list = []
        code = ast.Module(body=[node], type_ignores=[])
        exec(compile(code, path, "exec"), env)  # noqa: S102 - pinned digests only

    class CounterModel:
        model = _MODEL
        count_tokens = env["count_tokens"]
        get_max_token_count_for_single_tool = env["get_max_token_count_for_single_tool"]

        def get_context_window_size(self):
            return _WINDOW

        def _is_anthropic_model(self):
            return False

    llm = CounterModel()
    cap = llm.get_max_token_count_for_single_tool()
    require(cap == 25000)
    return SimpleNamespace(
        llm=llm, cap=cap, spill=env["spill_oversized_tool_result"], saved=saved, dropped=dropped
    )


def _check(api, control, prefix, pair, *, storage=False, forced=None):
    follow, client, _ = pair
    fresh = api.result_type(**deepcopy(client))
    require(fresh.to_llm_message() == follow[-1])
    control.saved.clear()
    control.dropped.clear()
    model = control.llm
    if forced is not None:
        model = SimpleNamespace(
            count_tokens=lambda **kw: SimpleNamespace(total_tokens=forced),
            get_max_token_count_for_single_tool=lambda: control.cap,
        )
    tokens = control.spill(fresh, model, Path("/synthetic") if storage else None)
    require(type(tokens) is int and tokens > 0)
    reply = fresh.to_llm_message()
    inline = tokens <= control.cap
    require((reply == follow[-1]) == inline)
    require(len(control.saved) == int(storage and not inline))
    require(len(control.dropped) == int(not storage and not inline))
    if control.saved:
        require(fresh.result.status.value == "success" and "Saved to:" in reply["content"])
        require(control.saved[0] == client["result"]["data"])
    if control.dropped:
        require(fresh.result.status.value == "error" and fresh.result.data is None)
    # No client or stored contents reach the reader. Even a saved preview is incomplete.
    groups = endpoint_progress.at_decision(prefix + [follow[0], reply])
    if inline:
        (group,) = groups
        require(group["coverage"] == "single_page" and group["new_pages"] == [2])
    else:
        require(not groups)
    return tokens


def run(source, jq):
    require(version("litellm") == "1.103.5" and version("tiktoken") == "0.13.0")
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    import litellm

    api = paged.upstream.load(source)
    limiter = _load(source, api, litellm)
    template = runner._templates(source)["jq"]
    buckets, totals, peaks = {}, Counter(), Counter()
    with runner.table._sandbox(jq, query_tools=True) as folder:
        for expr in fixture.lab.TEMPLATES:
            for n in (1, 8, 32, 100):
                for p in (1, 3):
                    obj = layouts.rich(n, p)
                    prefix, first, _ = fixture._dispatch(api, folder, template, obj, expr, "original", [])
                    results = {}
                    for arm in ("member", "slice"):
                        pair = fixture._dispatch(api, folder, template, obj, expr, arm, [first])
                        tokens = _check(api, limiter, prefix, pair)
                        require(_check(api, limiter, prefix, pair, storage=True) == tokens)
                        if n == 1 and p == 1:
                            for storage in (False, True):
                                for forced in (limiter.cap, limiter.cap + 1):
                                    require(
                                        _check(api, limiter, prefix, pair, storage=storage, forced=forced)
                                        == forced
                                    )
                                    totals["boundary_checks"] += 1
                        results[arm] = tokens
                        peaks[arm] = max(peaks[arm], tokens)
                    a, b = results["member"], results["slice"]
                    counts = Counter(
                        pairs=1,
                        member_tokens=a,
                        slice_tokens=b,
                        smaller=b < a,
                        larger=b > a,
                        equal=b == a,
                        member_inline=a <= limiter.cap,
                        slice_inline=b <= limiter.cap,
                        gained=b <= limiter.cap < a,
                        lost=a <= limiter.cap < b,
                    )
                    totals.update(counts)
                    buckets.setdefault(n, Counter()).update(counts)
    return {
        "model_for_counting": _MODEL,
        "cap": limiter.cap,
        "window": _WINDOW,
        "per_slice": buckets,
        "total": totals,
        "peak": peaks,
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    args = cli.parse_args()
    print(json.dumps(run(args.source, args.jq), sort_keys=True))
