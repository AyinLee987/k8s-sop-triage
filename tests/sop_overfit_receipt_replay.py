"""Malformed HTTP replies in both isolated dose paths, including a failing simulated reset."""

from __future__ import annotations

import json
import sys
from collections import Counter
from decimal import Decimal
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path(__file__).resolve().parent), str(Path.cwd() / "tests")]

from sop_overfit_cost_replay import trial

_USAGE = '"usage":{"prompt_tokens":1000,"completion_tokens":100}'
_TINY = '"usage":{"prompt_tokens":1,"completion_tokens":0}'
_ACTION = '{"id":"x","function":{"name":"submit_diagnosis","arguments":"{}"}}'
_CHOICES = '"choices":[{"message":{"tool_calls":[' + _ACTION + "]}}]"


def envelope(usage=_USAGE, choices=_CHOICES):
    return ("{" + usage + "," + choices + "}").encode()


def cases():
    return {
        "duplicate": [
            envelope(_USAGE + "," + _TINY),
            envelope(_USAGE + "," + _TINY.replace("usage", r"u\u0073age")),
            envelope(_TINY.replace("1,", '1000,"prompt_tokens":1,')),
            envelope(_TINY.replace(":0}", ':100,"completion_tokens":0}')),
        ],
        "damaged": [
            b"private-protocol-marker",
            b"\xff",
            b"null",
            b"[]",
            envelope(_USAGE + ',"extra":NaN'),
            envelope(_USAGE + ',"extra":1e400'),
            envelope(_USAGE + r',"extra":"\ud800"'),
        ],
        "shape": [
            envelope(choices='"choices":' + value)
            for value in (
                "[]",
                "[{}]",
                "[null]",
                '[{"message":true}]',
                '[{"message":{"content":[]}}]',
                '[{"message":{"tool_calls":[null]}}]',
                '[{"message":{"tool_calls":[{"id":"x","function":false}]}}]',
                '[{"message":{"tool_calls":[{"id":"x","function":{"name":"overview","arguments":{}}}]}}]',
            )
        ],
        "control": [
            envelope(),
            envelope(choices='"choices":[{"message":{"content":"private-protocol-marker"}}]'),
        ],
    }


def collect():
    rows = {}
    for backend in ("fake", "real"):
        groups = {}
        for name, bodies in cases().items():
            totals = Counter()
            for body in bodies:
                result = trial(backend, "first", reply=body)
                totals.update(
                    cases=1,
                    error=int(result["status"] == -1),
                    priced=int(Decimal(result["known"]) == Decimal("0.00042")),
                )
                totals.update({k: result[k] for k in ("sent", "records", "resets", "protocol", "unknown")})
            groups[name] = totals
        rows[backend] = groups
    rows["reset"] = trial("real", "first", reply=b"private-protocol-marker", reset_failure=True)
    return rows


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
