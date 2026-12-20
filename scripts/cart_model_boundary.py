"""Rebuild the frozen cart prompts at the Holmes-to-LiteLLM call, entirely offline."""

from __future__ import annotations

import argparse
import ast
import json
import logging
import time
from collections import Counter
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as Box

from scripts import cart_context_replay as context
from scripts import cart_status_revision as study
from triage import drift_prompt, holmes_io
from triage.redecision import require

_LLM = "c9e8202a53a0b0396c2f6dbeba271bd3175cad6db11ada38ae44821e6bb7a777"
_TAGS = "3dc9133996481380498694ed2d4b57f8079ba679712a434906f47458e19e6d8c"


def _load(llm, tags):
    require(sha256(llm).hexdigest() == _LLM and sha256(tags).hexdigest() == _TAGS)
    from litellm.types.utils import ModelResponse
    from pydantic import BaseModel

    env = {}
    exec(compile(tags, "pinned-tags", "exec"), env)  # noqa: S102 - digest checked above
    parse = env["parse_messages_tags"]

    types = {node.name: node for node in ast.parse(llm).body if isinstance(node, ast.ClassDef)}
    names = ("count_tokens", "completion")
    methods = [n for n in types["DefaultLLM"].body if getattr(n, "name", None) in names]
    require(tuple(n.name for n in methods) == names)
    methods[0].decorator_list = []

    # Use a deterministic size marker instead of estimating real tokenizer costs.
    def counter(*, model, messages, tools=None):
        return len(json.dumps([messages, tools], ensure_ascii=False))

    env = {
        "BaseModel": BaseModel,
        "time": time,
        "logging": logging,
        "ModelResponse": ModelResponse,
        "litellm": Box(token_counter=counter),
        "THINKING": None,
        "EXTRA_HEADERS": None,
        "REASONING_EFFORT": None,
        "LLM_EXTRA_STRIP_MESSAGE_FIELDS": set(),
        "AZURE_AD_TOKEN_AUTH": False,
        "LLM_REQUEST_TIMEOUT": 1,
        "_is_bedrock_route": lambda *_: False,
        "_is_gemini_route": lambda *_: False,
        "call_with_rate_limit_retry": lambda fn, **kw: fn(),
    }
    module = ast.Module(body=[types["ContextWindowUsage"], *methods], type_ignores=[])
    code = compile(module, "pinned-llm", "exec")
    exec(code, env)  # noqa: S102 - fixed count, completion and usage definitions only

    def model(send):
        client = Box(
            model="local-fixture",
            args={},
            allowed_openai_params=None,
            api_key=None,
            api_base=None,
            api_version=None,
            conversation_id=None,
            tracer=Box(wrap_llm=lambda _: Box(completion=send)),
            _is_anthropic_model=lambda: False,
            get_litellm_corrected_name_for_robusta_ai=lambda: "local-fixture",
            get_context_window_size=lambda: 1000000,
            get_maximum_output_token=lambda: 512,
        )
        for name in names:
            setattr(client, name, env[name].__get__(client))
        return client

    return model, parse, env["ContextWindowUsage"]


def _exchange(llm, tags, limiter, stats):
    model, parse, usage = _load(llm, tags)
    limit = context.bind(limiter, usage_type=usage)

    class Exchange(context.exchange(limit, stats, adapt=True)):
        def bind(self, env, host):
            super().bind(env, host)
            prepare = env["parse_messages_tags"]
            env["parse_messages_tags"] = lambda h: parse(prepare(h))
            host.llm = model(self.completion)
            env["add_token_count_to_metadata"] = lambda **kw: None

            def count(messages, *args):
                event = env["_emit_token_count"](host, messages, *args)
                self.count(messages, *args)
                require(all(holmes_io.valid_counter(m["token_count"]) for m in messages))
                require(drift_prompt._clean(messages))
                stats["counted_events"] += 1
                return event

            host._emit_token_count = count

        def completion(self, *, messages, **kw):
            require(all("token_count" not in m for m in messages))
            require(kw["model"] == "local-fixture" and kw["api_key"] is None)
            stats["captured"] += 1
            notes = sum(
                m["content"].count(drift_prompt._CART_FOLLOWUP) for m in messages if m["role"] == "tool"
            )
            require(notes == int(len(self.inputs) == 2))
            stats["supplements"] += notes
            return super().completion(messages=messages, **kw)

    return Exchange


def run(source, limiter, llm, tags):
    stats = Counter()
    actual = _exchange(llm.read_bytes(), tags.read_bytes(), limiter.read_bytes(), stats)
    data = study.pages(source, exchange=actual)
    require(holmes_io._same_json(study.pages(source), data))
    sample = holmes_io.parse_object(study.SAMPLE.read_bytes())
    study.summarize(data, sample)  # verifies every original draft and review digest
    streams = len(data) * len(study.ARMS)
    require(stats["limits"] == stats["captured"] == 3 * streams)
    require(stats["supplements"] == streams and stats["new_lists"] == 2 * streams)
    return {**stats, "streams": streams, "frozen_conversations": len(sample["runs"]), "live_calls": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "limiter", "llm", "tags"):
        parser.add_argument("--" + key, type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(**vars(args)), sort_keys=True))
