"""Validate a single Holmes CLI result before exposing it to batch consumers."""

from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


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
        raise ValueError("expected a result object")
    return data


def problem(data: dict) -> str | None:
    if data.get("error"):
        return "holmes_error"
    if not isinstance(data.get("result"), str) or not data["result"].strip():
        return "missing_answer"
    if data.get("finish_reason") not in (None, "stop"):
        return "incomplete_answer"
    calls = data.get("tool_calls", [])
    if not isinstance(calls, list) or not all(isinstance(item, dict) for item in calls):
        return "invalid_calls"
    for key in ("num_llm_calls", "total_tokens", "prompt_tokens", "completion_tokens", "cached_tokens"):
        n = data.get(key)
        if n is not None and (type(n) is not int or n < 0):
            return "invalid_usage"
    return None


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
