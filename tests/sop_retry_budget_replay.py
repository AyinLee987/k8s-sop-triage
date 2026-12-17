"""Count outgoing requests at a mocked HTTP boundary, including retries inside a child phase."""

from __future__ import annotations

import io
import json
import sys
from collections import Counter
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from triage.budget import Budget, BudgetExceeded
from triage.llm import LLMClient

ERRORS = (429, 500, 502, 503, 504, "timeout", "transport")
CONTROLS = ("immediate", "permanent", "no_retry", "deadline", "local_max", "zero")
_REPLY = json.dumps(
    {"usage": {"prompt_tokens": 10, "completion_tokens": 2}, "choices": [{"message": {"content": "ok"}}]}
).encode("utf8")


def run(errors, *, cap=3, child=False, seconds=60, retries=2):
    client = LLMClient("https://offline.invalid", "synthetic", model="offline", max_retries=retries)
    parent = Budget(max_model_calls=cap + int(child), total_seconds=seconds)
    if child:
        parent.charge_model()
    current = parent.child(6, 6) if child else parent
    attempts = []
    sleeps = []

    def send(request, timeout):
        assert request.full_url == "https://offline.invalid/chat/completions"
        i = len(attempts)
        attempts.append(timeout)
        if i == len(errors):
            return io.BytesIO(_REPLY)
        issue = errors[i]
        if issue == "timeout":
            raise TimeoutError
        if issue == "transport":
            raise URLError("offline")
        raise HTTPError(request.full_url, issue, "offline", {}, io.BytesIO())

    with patch("triage.llm.urllib.request.urlopen", send), patch("triage.llm.time.sleep", sleeps.append):
        try:
            outcome = client.chat([{"role": "user", "content": "check"}], current).content
        except BudgetExceeded as exc:
            outcome = exc.reason
        finally:
            if child:
                parent.absorb(current)
    charged = parent.model_calls - int(child)
    retry_charges = parent.snapshot().get("model_retry_calls", 0)
    return outcome, {
        "cases": 1,
        "sent": len(attempts),
        "charged": charged,
        "over": max(0, len(attempts) - cap),
        "retries": retry_charges,
        "sleep_steps": len(sleeps),
        "success": int(outcome == "ok"),
        "usage": client.usage.prompt_tokens + client.usage.completion_tokens,
        "blocked": int(outcome == "max_model_calls"),
    }


def control(case):
    return {
        "immediate": ((), {}),
        "permanent": ((400,), {}),
        "no_retry": ((503,), {"retries": 0}),
        "deadline": ((503,), {"seconds": 2}),
        "local_max": ((503, 503, 503), {"cap": 9}),
        "zero": ((), {"cap": 0}),
    }[case]


def collect():
    totals = {}
    for group, cap in (("one", 1), ("two", 2), ("room", 3), ("controls", None)):
        stats = Counter()
        for child in (False, True):
            for case in CONTROLS if cap is None else ERRORS:
                errors, kw = control(case) if cap is None else ((case, case), {"cap": cap})
                _, result = run(errors, child=child, **kw)
                stats.update(result)
        totals[group] = stats
    return totals


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True))
