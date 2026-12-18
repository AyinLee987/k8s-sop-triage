"""Per-experiment cost threshold and credential-free request receipts."""

from __future__ import annotations

import json
from decimal import Decimal

from triage.budget import BudgetExceeded


class DryRunMeter:
    """Gate each logical request. Use only with transport retries disabled."""

    def __init__(self, client, limit, price_in, price_out, path, *, limit_reason="dry_run_cost_limit"):
        self.client = client
        self.usage = client.usage
        self.limit = Decimal(str(limit))
        self.limit_reason = limit_reason
        self.prompt_price = Decimal(str(price_in))
        self.output_price = Decimal(str(price_out))
        self.path = path
        self.preflight = True
        self.invalid_response = False
        self.attempts = 0
        self.unknown = 0
        self.initial = {}
        self.save()

    def describe(self):
        return self.client.describe()

    @property
    def complete_receipts(self):
        return self.attempts - self.unknown

    @property
    def known(self):
        return (
            self.usage.prompt_tokens * self.prompt_price + self.usage.completion_tokens * self.output_price
        ) / 1_000_000

    def stop_reason(self):
        if self.invalid_response:
            return "model_invalid_response"
        if self.unknown:
            return "model_usage_unknown"
        if self.known >= self.limit:
            return self.limit_reason
        return None

    def save(self):
        current = {
            "attempts": self.attempts,
            "unknown_attempts": self.unknown,
            "prompt_tokens": self.usage.prompt_tokens,
            "completion_tokens": self.usage.completion_tokens,
            "known_usd": str(self.known),
        }
        if self.preflight:
            self.initial = current
        bill = {
            **current,
            "schema": 1,
            "preflight": self.initial,
            "limit_usd": str(self.limit),
            "prompt_usd_per_m": str(self.prompt_price),
            "completion_usd_per_m": str(self.output_price),
            "blocked_by": self.stop_reason(),
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(bill, sort_keys=True) + "\n", encoding="utf8")
        tmp.replace(self.path)

    def chat(self, messages, budget, **kwargs):
        if reason := self.stop_reason():
            raise BudgetExceeded(reason)
        used = budget.model_calls
        before = self.usage.prompt_tokens + self.usage.completion_tokens
        complete = False
        try:
            reply = self.client.chat(messages, budget, **kwargs)
            after = self.usage.prompt_tokens + self.usage.completion_tokens
            complete = getattr(self.client, "last_usage_complete", after > before)
            if not complete:
                raise BudgetExceeded("model_usage_unknown")
            return reply
        except BudgetExceeded as exc:
            if exc.reason == "model_invalid_response":
                self.invalid_response = True
                # A broken choice does not erase independently valid usage.
                complete = getattr(self.client, "last_usage_complete", False) is True
            raise
        finally:
            # A local budget refusal does not imply an unreported supplier request.
            attempts = budget.model_calls - used
            if attempts:
                self.attempts += attempts
                self.unknown += attempts - int(complete)
                self.save()
