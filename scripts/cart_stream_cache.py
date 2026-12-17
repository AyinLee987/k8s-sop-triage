"""Test the pinned history-token cache with locally constructed unsigned message envelopes."""

from __future__ import annotations

import ast
import json
import time
from hashlib import sha256
from types import SimpleNamespace as Box

from scripts import cart_stream_dispatch as loop
from triage import holmes_io

SHA = "c9e8202a53a0b0396c2f6dbeba271bd3175cad6db11ada38ae44821e6bb7a777"
PROFILES = ("cache", "indexed", "combined", "refusal", "wrong_index", "extra")


def _cost(message):
    # Synthetic deterministic marker. Never estimate billing from this value.
    return len(json.dumps({k: v for k, v in message.items() if k != "token_count"}, sort_keys=True))


def load(path):
    source = holmes_io.read_payload(path)
    loop._require(sha256(source).hexdigest() == SHA)
    (cls,) = [n for n in ast.parse(source).body if getattr(n, "name", None) == "DefaultLLM"]
    (method,) = [n for n in cls.body if getattr(n, "name", None) == "count_tokens"]
    env = {
        "sentry_sdk": Box(trace=lambda f: f),
        "time": time,
        "logging": Box(debug=loop._ignore),
        "litellm": Box(token_counter=lambda messages, **kw: sum(map(_cost, messages))),
        "ContextWindowUsage": Box,
    }
    tree = ast.Module(body=[method], type_ignores=[])
    exec(compile(tree, "holmes/core/llm.py", "exec"), env)  # noqa: S102 - pinned method only
    return env["count_tokens"]


class Profile:
    def __init__(self, key, count):
        self.key = key
        self.count = count
        self.emissions = 0

    def decorate(self, batch):
        if self.key == "cache":
            return
        batch["provider_specific_fields"] = {"refusal": None}
        for i, call in enumerate(batch["tool_calls"]):
            call["index"] = i
        if len(batch["tool_calls"]) > 1:
            if self.key == "refusal":
                batch["provider_specific_fields"]["refusal"] = "fixture"
            if self.key == "wrong_index":
                batch["tool_calls"][-1]["index"] = 0
            if self.key == "extra":
                batch["provider_specific_fields"]["signature"] = "fixture"

    def bind(self, env, host):
        host.llm._is_anthropic_model = lambda: False
        host.llm.count_tokens = self.count.__get__(host.llm)
        env.update(
            add_token_count_to_metadata=loop._ignore,
            build_stream_event_token_count=lambda **kw: Box(event="count"),
        )
        self.emit_upstream = env["_emit_token_count"].__get__(host)

    def emit(self, messages, *args):
        if self.key == "indexed":
            return Box(event="count")
        event = self.emit_upstream(messages, *args)
        self.emissions += 1
        for message in messages:
            self.visible(message)
        return event

    def visible(self, message):
        if self.key == "indexed":
            loop._require("token_count" not in message)
            return message
        # Check the cache against the *actual* historical arguments, including
        # the optional suffix. Ignore no other difference in either direction.
        loop._require(message["token_count"] == _cost(message))
        return {k: v for k, v in message.items() if k != "token_count"}


def compare(programs, session, logs, lines, count, totals):
    for mode in ("aligned", "slice_port"):
        for wrapped in (False, True):
            for reverse in (False, True):
                for key in PROFILES:
                    profile = Profile(key, count)
                    arm = "target" if key in ("cache", "indexed", "combined") else "held"
                    stats = loop._exercise(
                        programs,
                        session,
                        logs,
                        lines,
                        mode,
                        wrapped,
                        reverse,
                        arm,
                        split=False,
                        profile=profile,
                    )
                    loop._require(profile.emissions == (0 if key == "indexed" else 5))
                    stats.update(emissions=profile.emissions)
                    totals[key].update(stats)
