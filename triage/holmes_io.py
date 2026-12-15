"""Validate a single Holmes CLI result before exposing it to batch consumers."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory


def _unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("ambiguous output")
    return value


def _invalid_number(_):
    raise ValueError("invalid JSON number")


def read_response(path: Path) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("missing result")
    return parse_object(path.read_bytes())


def parse_object(payload: str | bytes) -> dict:
    data = json.loads(payload, object_pairs_hook=_unique, parse_constant=_invalid_number)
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


def usage(data: dict) -> dict:
    return {k: data[k] for k in USAGE_FIELDS if valid_counter(data.get(k))}


def problem(data: dict) -> str | None:
    if issue := outcome_problem(data):
        return issue
    if not isinstance(data.get("result"), str) or not data["result"].strip():
        return "missing_answer"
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


def diagnosis_block(answer: str) -> tuple[dict | None, str]:
    """Parse the last complete decision, never a nested object or an earlier draft.

    This reader is for diagnosis and review only. The loop checks executable plans
    independently. A well-formed block with prose following it is not a final decision.
    """
    if not isinstance(answer, str) or not answer.strip():
        return None, "missing"
    text = answer.strip()
    fence = chr(96) * 3
    markers = list(re.finditer(r"(?im)^[ \t]*" + fence + r"json\b[ \t]*", text))
    tail = ""
    if markers:
        raw, end, tail = text[markers[-1].end() :].partition(fence)
        if not end:
            return None, "malformed"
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
