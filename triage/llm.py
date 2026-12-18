"""OpenAI-compatible chat client (DeepSeek by default), stdlib only.

Every outgoing chat attempt, including each explicit retry, consumes one model call.
Token usage is accumulated so cost can be reported per run.
"""
from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from triage import holmes_io
from triage.budget import Budget, BudgetExceeded


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0

    def add(self, usage: dict | None) -> None:
        usage = usage or {}
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        details = usage.get("prompt_tokens_details") or {}
        self.cached_tokens += int(details.get("cached_tokens") or usage.get("prompt_cache_hit_tokens") or 0)

    def cost_usd(self, input_per_m: float, output_per_m: float) -> float:
        return round(self.prompt_tokens / 1e6 * input_per_m + self.completion_tokens / 1e6 * output_per_m, 5)


@dataclass
class ChatResult:
    content: str
    tool_calls: list[dict] = field(default_factory=list)  # [{"id","name","arguments"(dict)}]
    raw_message: dict = field(default_factory=dict)
    finish_reason: str | None = None


def _json_object(text: str) -> dict:
    data = holmes_io.parse_object(text)
    if not holmes_io._same_json(data, data):
        raise ValueError("invalid JSON values")
    return data


def _choice(data: dict) -> tuple[dict, list[dict]]:
    """Only accept the single assistant response requested by this client."""
    choices = data.get("choices")
    if holmes_io.reported_error(data.get("error")) or not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("missing or ambiguous choice")
    choice = choices[0]
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
        raise ValueError("missing assistant message")
    content, tools = message.get("content"), message.get("tool_calls")
    if content is not None and not isinstance(content, str):
        raise ValueError("invalid message text")
    if tools is not None and not isinstance(tools, list):
        raise ValueError("invalid tool batch")
    if not tools and not (content or "").strip():
        raise ValueError("empty message")
    # Some older adapters omit the completion marker. An explicit marker must
    # agree with the returned payload, even if the JSON prefix parses in full.
    expected = "tool_calls" if tools else "stop"
    for part in (choice, message):
        if ("finish_reason" in part and part["finish_reason"] != expected
                or holmes_io.reported_error(part.get("error"))
                or part.get("refusal") not in (None, "")
                or part.get("function_call") is not None):
            raise ValueError("incomplete or conflicting model choice")
    calls, ids = [], set()
    for tool in tools or ():
        if not isinstance(tool, dict) or tool.get("type", "function") != "function":
            raise ValueError("invalid call")
        key, fn = tool.get("id"), tool.get("function")
        if not isinstance(fn, dict) or not isinstance(key, str) or not key.strip() or key in ids:
            raise ValueError("invalid tool identity")
        ids.add(key)
        name, raw = fn.get("name"), fn.get("arguments")
        if not isinstance(name, str) or not name.strip() or not isinstance(raw, str):
            raise ValueError("invalid function")
        try:
            args = _json_object(raw)
        except (ValueError, OverflowError, RecursionError):
            # Preserve the existing feedback path for malformed model-generated
            # argument text. Never pick the last of two conflicting fields.
            args = {"_unparsed": raw}
        calls.append({"id": key, "name": name, "arguments": args})
    return message, calls


class LLMClient:
    def __init__(self, base_url: str | None = None, api_key: str | None = None, model: str | None = None,
                 temperature: float = 0.0, max_retries: int = 2):
        self.base_url = (base_url or os.getenv("LLM_BASE_URL", "https://api.deepseek.com")).rstrip("/")
        self.api_key = api_key or os.getenv("LLM_API_KEY", "")
        self.model = model or os.getenv("LLM_MODEL", "deepseek-flash")
        self.temperature = temperature
        self.max_retries = max_retries
        self.usage = Usage()
        self.complete_receipts = 0

    def describe(self) -> dict:
        return {"base_url": self.base_url, "model": self.model, "temperature": self.temperature}

    def chat(self, messages: list[dict], budget: Budget, tools: list[dict] | None = None, trace=None,
             label: str = "chat") -> ChatResult:
        timeout = budget.charge_model()
        self.last_usage_complete = False
        body = {"model": self.model, "messages": messages, "temperature": self.temperature}
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        started = time.monotonic()
        data = self._post(body, timeout, budget)
        receipt = data.get("usage")
        if not isinstance(receipt, dict):
            receipt = {}
        # Never subtract a malformed charge or silently coerce booleans into tokens.
        counts = {k: receipt[k] for k in ("prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens")
                  if holmes_io.valid_counter(receipt.get(k))}
        details = receipt.get("prompt_tokens_details")
        if isinstance(details, dict) and holmes_io.valid_counter(details.get("cached_tokens")):
            counts["prompt_tokens_details"] = {"cached_tokens": details["cached_tokens"]}
        complete = "prompt_tokens" in counts and "completion_tokens" in counts
        subtotal = counts.get("prompt_tokens", 0) + counts.get("completion_tokens", 0)
        if "total_tokens" in receipt:
            total = receipt["total_tokens"]
            # Keep valid partial counts unless the receipt contradicts them.
            if not holmes_io.valid_counter(total) or total < subtotal or (complete and total != subtotal):
                counts.clear()
                complete = False
        self.usage.add(counts)
        self.last_usage_complete = complete and subtotal > 0
        if self.last_usage_complete:
            self.complete_receipts += 1
        try:
            message, calls = _choice(data)
        except (ValueError, OverflowError, RecursionError):
            raise BudgetExceeded("model_invalid_response") from None
        if trace is not None:
            u = counts
            trace.add(type="model", name=label, ms=round((time.monotonic() - started) * 1000),
                      prompt_tokens=u.get("prompt_tokens"), completion_tokens=u.get("completion_tokens"),
                      tool_calls=[c["name"] for c in calls])
        return ChatResult(message.get("content") or "", calls, message, data["choices"][0].get("finish_reason"))

    def _post(self, body: dict, timeout: float, budget: Budget) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {self.api_key}"},
        )
        attempt = 0
        while True:
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return _json_object(resp.read().decode("utf-8"))
            except (ValueError, OverflowError, RecursionError, http.client.IncompleteRead):
                raise BudgetExceeded("model_invalid_response") from None
            except urllib.error.HTTPError as exc:
                exc.close()
                retryable = exc.code in (429, 500, 502, 503, 504)
                if not retryable or attempt >= self.max_retries:
                    raise BudgetExceeded(f"model_http_{exc.code}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                if attempt >= self.max_retries:
                    raise BudgetExceeded("model_unreachable_or_timeout") from exc
            # Refuse before backoff when no attempt is available. Only charge
            # once we are about to send and the deadline still permits it.
            try:
                budget.check_model_limit()
                attempt += 1
                pause = min(2 ** attempt, 8)
                if budget.remaining() <= pause + 1:
                    raise BudgetExceeded("deadline_during_model_retry")
                time.sleep(pause)
                timeout = budget.charge_model(retry=True)
            except BudgetExceeded:
                # Distinguish an unanswered transport failure from the ordinary
                # per-diagnosis limit reached after a valid model response.
                budget.model_retry_interrupted = True
                raise


class FakeLLM:
    """Scripted model for offline tests. `script` is a list of ChatResult or callables(messages)->ChatResult."""

    def __init__(self, script: list):
        self.script = list(script)
        self.usage = Usage()
        self.seen: list[list[dict]] = []

    def describe(self) -> dict:
        return {"model": "fake"}

    def chat(self, messages, budget, tools=None, trace=None, label="chat") -> ChatResult:
        budget.charge_model()
        self.seen.append(json.loads(json.dumps(messages, ensure_ascii=False)))
        if not self.script:
            raise BudgetExceeded("fake_script_exhausted")
        item = self.script.pop(0)
        result = item(messages) if callable(item) else item
        self.usage.add({"prompt_tokens": 1000, "completion_tokens": 100})
        if trace is not None:
            trace.add(type="model", name=label, tool_calls=[c["name"] for c in result.tool_calls])
        return result
