"""Validate a single Holmes CLI result before exposing it to batch consumers."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import NamedTuple


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("ambiguous output")
    return value


def _invalid_number(_):
    raise ValueError("invalid JSON number")


def read_payload(path: Path) -> bytes:
    """Read once so callers can parse and hash the same bytes, including original line endings."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing result")
    return path.read_bytes()


def read_response(path: Path) -> dict:
    return parse_object(read_payload(path))


def parse_json(payload: str | bytes):
    """Reject duplicate keys and nonstandard number literals at every nesting level."""
    return json.loads(payload, object_pairs_hook=_unique, parse_constant=_invalid_number)


def parse_object(payload: str | bytes) -> dict:
    data = parse_json(payload)
    if not isinstance(data, dict):
        raise ValueError("expected a result object")  # noqa: TRY004 - invalid JSON document shape
    return data


def reported_error(value) -> bool:
    """Only absence, JSON null, false or an empty string indicate no error. Even 0 is ambiguous."""
    return value is not None and value is not False and value != ""


def outcome_problem(data: dict) -> str | None:
    """Check only status at this level. Failed tools can be part of a successful investigation."""
    if reported_error(data.get("error")):
        return "holmes_error"
    for key in ("exit", "holmes_exit"):
        if key in data and (type(data[key]) is not int or data[key] != 0):
            return "holmes_error"
    if data.get("finish_reason") not in (None, "stop"):
        return "incomplete_answer"
    return None


USAGE_FIELDS = ("num_llm_calls", "total_tokens", "prompt_tokens", "completion_tokens", "cached_tokens")


def valid_counter(value) -> bool:
    return type(value) is int and 0 <= value < 2**63


def replay_counts_match(data: dict, turns: int) -> bool:
    """Require every declared count to agree with a complete, uncompacted replay.

    Chat metadata is retained by older receivers even when top-level counters
    were not. Billing data under metadata.costs is not a transcript header.
    """
    headers = [data]
    if "result" not in data and "analysis" in data:
        if "unverified_chat_history" in data:
            return False
        if isinstance(meta := data.get("metadata"), dict):
            headers.append(meta)
    return all(
        key not in header or (valid_counter(header[key]) and header[key] == expected)
        for header in headers
        for key, expected in (("num_compactions", 0), ("num_llm_calls", turns))
    )


def supported_tool_prompt(data: dict) -> bool:
    """Only chat can omit the prompt version. A declared version must be supported."""
    if "result" in data or "analysis" not in data:
        return data.get("prompt_version") == "v4"
    meta = data.get("metadata")
    return data.get("prompt_version", "v4") == "v4" and (
        not isinstance(meta, dict) or meta.get("prompt_version", "v4") == "v4"
    )


def usage(data: dict) -> dict:
    return {k: data[k] for k in USAGE_FIELDS if valid_counter(data.get(k))}


def _completion_status(part: dict) -> str | None:
    if issue := outcome_problem(part):
        return issue
    if reported_error(part.get("refusal")) or part.get("record_only"):
        return "holmes_error"
    if part.get("function_call") is not None:
        return "incomplete_answer"
    if part.get("report_status") in ("missing", "incomplete_answer", "reported_error"):
        return "incomplete_answer"
    return None


def envelope_problem(data: dict) -> str | None:
    """Only response and model status. A single failed tool may have been retried."""
    if issue := _completion_status(data):
        return issue
    meta = data.get("metadata")
    if meta is not None:
        if not isinstance(meta, dict):
            return "invalid_output"
        return _completion_status(meta)
    return None


def _same_json(a, b):
    """Compare decoded JSON without rebuilding long logs at every evidence check."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return False
        for key, value in a.items():
            if not isinstance(key, str) or not _same_json(value, b[key]):
                return False
            key.encode("utf-8")
        return True
    if isinstance(a, list):
        return len(a) == len(b) and all(_same_json(x, y) for x, y in zip(a, b))
    if isinstance(a, str):
        if a != b:
            return False
        a.encode("utf-8")  # Reject unpaired surrogates in a transcript.
        return True
    if isinstance(a, float):
        return math.isfinite(a) and a.hex() == b.hex()
    return (a is None or isinstance(a, (bool, int))) and a == b


def history_conflict(data: dict) -> bool:
    """Two populated aliases must encode the same transcript, including tool results.

    JSON object key order is irrelevant. Python equality would conflate e.g.
    true, 1 and 1.0 in arguments or counters. Keep strings and list order exact.
    """
    first, second = data.get("messages"), data.get("conversation_history")
    if not (isinstance(first, list) and first and isinstance(second, list) and second):
        return False

    try:
        return not _same_json(first, second)
    except (UnicodeEncodeError, RecursionError):
        return True


def history(data: dict, *, chat: bool | None = None) -> list | None:
    """Read one unambiguous transcript, also for legacy context audits without a final result."""
    if chat is None:
        chat = "result" not in data
    selected = None
    for key in ("messages", "conversation_history"):
        if key not in data:
            continue
        value = data[key]
        if chat and (value is None or value == []):
            continue
        if not isinstance(value, list) or not value:
            return None
        if selected is not None:
            return None if history_conflict(data) else selected
        selected = value
    return selected


def completed_tools(messages):
    """Index a completed transcript by call ID without accepting requests from replies.

    Late and interleaved replies are allowed. Evidence consumers still need to
    check the archive, function, parameters, response and time of visibility.
    """
    if not isinstance(messages, (list, tuple)) or not messages:
        raise ValueError("missing tool history")
    requests, replies = {}, {}
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError("invalid tool history")  # noqa: TRY004 - malformed transcript data
        role = message.get("role")
        batch = message.get("tool_calls")
        if role == "assistant":
            if batch is None:
                continue
            if not isinstance(batch, list):
                raise ValueError("invalid tool request batch")
            for request in batch:
                cid = request.get("id") if isinstance(request, dict) else None
                if not isinstance(cid, str) or not cid.strip() or cid in requests:
                    raise ValueError("invalid or duplicate tool request")
                requests[cid] = request
        elif batch not in (None, []):
            raise ValueError("tool request outside assistant turn")
        elif role == "tool":
            cid = message.get("tool_call_id")
            if not isinstance(cid, str) or cid not in requests or cid in replies:
                raise ValueError("unexpected tool reply")
            replies[cid] = message
        elif role not in ("system", "developer", "user"):
            raise ValueError("unknown tool history role")
    if requests.keys() != replies.keys():
        raise ValueError("missing tool reply")
    return requests, replies


def evidence_history(data: dict) -> list | None:
    """Use verified replies for evidence. Preserve original headers for cost and receipt checks."""
    messages = history(data)
    if messages and "coach_feedback_mode" in data:
        from triage import coach_experiment

        return coach_experiment.evidence(data, messages)
    if not messages or "cart_feedback_mode" not in data:
        return messages
    from triage import cart_experiment

    return cart_experiment.evidence(data, messages)


def terminal_problem(data: dict, text: object, *, chat: bool = False) -> str | None:
    """Validate the completion, not individual tool queries or a diagnosis inside it.

    Old CLI files can lack a transcript. If supplied, each history must confirm the
    same final decision and agree in full. A chat may omit a history with null/[].
    """
    if issue := envelope_problem(data):
        return issue
    if not isinstance(text, str) or not text.strip():
        return "missing_answer"
    for key in ("messages", "conversation_history"):
        if key not in data:
            continue
        transcript = data[key]
        if chat and (transcript is None or transcript == []):
            continue
        if not isinstance(transcript, list) or not transcript or not isinstance(transcript[-1], dict):
            return "invalid_history"
        last = transcript[-1]
        if issue := _completion_status(last):
            return issue
        if last.get("role") != "assistant" or last.get("tool_calls") not in (None, []):
            return "incomplete_answer"
        content = last.get("content")
        if not isinstance(content, str) or content.strip() != text.strip():
            return "answer_mismatch"
    if history_conflict(data):
        return "invalid_history"
    return None


def problem(data: dict) -> str | None:
    """The CLI contract always requires result, even when analysis is also present."""
    return _response_problem(data, chat=False)


def tool_history_problem(data: dict) -> str | None:
    """Check stored CLI or alert chat evidence without assigning a prompt version."""
    chat = "result" not in data
    if not history(data, chat=chat):
        return "invalid_history"
    return _response_problem(data, chat=chat)


def _response_problem(data: dict, *, chat: bool) -> str | None:
    text = data.get("analysis" if chat else "result")
    if issue := terminal_problem(data, text, chat=chat):
        return issue
    calls = data.get("tool_calls", [])
    if not isinstance(calls, list) or not all(isinstance(item, dict) for item in calls):
        return "invalid_calls"
    for key in USAGE_FIELDS:
        n = data.get(key)
        if n is not None and not valid_counter(n):
            return "invalid_usage"
    try:
        # json.loads accepts exponent overflow and escaped lone surrogates. Test
        # the publication format here so callers can still record valid counters.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError, TypeError):
        return "invalid_output"
    return None


def run_cli(cmd: list[str], env: dict, out: Path) -> dict:
    """Run one Holmes command. A partial file is never visible at the public result path.

    Keep validated counters even when the child fails after writing its response.
    The caller adds its local metadata and publishes the returned object once.
    """
    if out.exists() or out.is_symlink():
        return {"error": "existing_output", "exit": None, "wall_s": 0}
    started = time.monotonic()
    data, code = {}, None
    with TemporaryDirectory(prefix=".holmes-", dir=out.parent) as tmp:
        response = Path(tmp) / out.name
        try:
            proc = subprocess.run(
                [*cmd, "--json-output-file", str(response)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=1500,
                stdin=subprocess.DEVNULL,
            )
            code = proc.returncode
            failure = "holmes_exit" if code else None
        except subprocess.TimeoutExpired:
            failure = "holmes_timeout"
        except OSError:
            failure = "holmes_start"
        try:
            data = read_response(response)
        except (OSError, ValueError, RecursionError):
            failure = failure or "invalid_output"
        failure = failure or problem(data)
    if failure:
        data = {**usage(data), "error": failure, "usage_incomplete": True}
    if data.get("total_tokens") is None:
        data["usage_incomplete"] = True
    data.update(exit=code, wall_s=round(time.monotonic() - started))
    return data


def write_atomic(path: Path, text: str) -> None:
    """Publish a complete file. Concurrent containers often have the same PID."""
    with NamedTemporaryFile(dir=path.parent, prefix="." + path.name + "-", suffix=".tmp", delete=False) as tmp:
        staging = Path(tmp.name)
        try:
            tmp.write(text.encode("utf-8"))
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            staging.unlink(missing_ok=True)
            raise
    try:
        os.replace(staging, path)
    finally:
        staging.unlink(missing_ok=True)


class JsonFence(NamedTuple):
    body_start: int
    body_end: int
    end: int
    blocks: int
    multiline: bool


_TICKS = chr(96) * 3
_MARKER = re.compile(r"[ \t]*(`{3,}|~{3,})")
_JSON_TAG = re.compile(r"json\b[ \t]*", re.ASCII | re.IGNORECASE)
_OUTER = re.compile(r'(?m)^[ \t]*(\{|\[\s*(?:["{\[0-9-]|true\b|false\b|null\b|$))')
_COMPACT_END = re.compile(r"}[ \t]*(```)[ \t]*\r?$")


def json_fence(text: str, *, lowercase_only: bool = False) -> JsonFence | None:
    """Locate the last top-level three-backtick JSON block, without parsing its contents.

    Return original string offsets. Callers must check the tail at span.end.
    Other Markdown fences shield their contents. An unfinished fence is an
    error, never a reason to reuse an earlier decision.
    """
    if _TICKS not in text and "~~~" not in text:
        return None
    active = None
    body = last = None
    blocks = 0
    outside = 0
    standalone = False
    for line in re.finditer(r"(?m)^.+", text):
        start, end = line.span()
        mark = _MARKER.match(text, start, end)
        if active is None:
            if not mark:
                continue
            active = mark[1]
            blocks += 1
            tag = _JSON_TAG.match(text, mark.end(), end)
            # Only scan the gap after the previous fence. Skip each complete
            # bare value once, including nested lines in pretty-printed drafts.
            while outer := _OUTER.search(text, outside, start):
                try:
                    _, outside = json.JSONDecoder().raw_decode(text, outer.start(1))
                except (ValueError, RecursionError):
                    raise ValueError("unfinished outer JSON") from None
            if active != _TICKS or not tag or (lowercase_only and not tag[0].startswith("json")):
                continue
            standalone = tag.end() == end or (tag.end() == end - 1 and text[end - 1] == "\r")
            body = end + 1 if standalone else tag.end()
        elif mark:
            if not mark[1].startswith(active) or text[mark.end() : end].strip(" \t\r"):
                if body is not None:
                    raise ValueError("unexpected fence inside JSON")
                continue
            if body is not None:
                if mark[1] != _TICKS:
                    raise ValueError("unexpected JSON closing fence")
                stop = start - (2 if text.endswith("\r\n", 0, start) else 1)
                last = JsonFence(body, max(body, stop), mark.end(), blocks, standalone)
            outside = mark.end()
            active = body = None
            continue
        # Compact answers can close immediately after the object's final }.
        # A marker inside a JSON string must not terminate the block.
        if body is not None and (close := _COMPACT_END.search(text, max(body, start), end)):
            last = JsonFence(body, close.start(1), close.end(1), blocks, False)
            outside = close.end(1)
            active = body = None
    if active is not None:
        raise ValueError("unfinished fence")
    return last


def diagnosis_block(answer: str) -> tuple[dict | None, str]:
    """Parse the last complete decision, never a nested object or an earlier draft.

    This reader is for diagnosis and review only. The loop checks executable plans
    independently. A well-formed block with prose following it is not a final decision.
    """
    if not isinstance(answer, str) or not answer.strip():
        return None, "missing"
    text = answer.strip()
    try:
        span = json_fence(text)
    except ValueError:
        return None, "malformed"
    tail = ""
    if span:
        raw, tail = text[span.body_start : span.body_end], text[span.end :]
    elif text.startswith("{"):
        raw = text
    else:
        return None, "unstructured"
    try:
        block = parse_object(raw.strip())
        # Exclude numeric overflow and escaped lone surrogates before publishing.
        json.dumps(block, ensure_ascii=False, allow_nan=False).encode("utf8")
    except (ValueError, RecursionError):
        return None, "malformed"
    if issue := outcome_problem(block):
        return None, "reported_error" if issue == "holmes_error" else issue
    if tail.strip():
        return None, "nonfinal"
    return block, "complete"


def valid_batch_claims(claims) -> bool:
    """The batch log keeps only lists with nonblank root objects and reasons."""
    return isinstance(claims, list) and all(
        isinstance(item, dict)
        and all(isinstance(item.get(key), str) and item[key].strip() for key in ("object", "cause"))
        for item in claims
    )
