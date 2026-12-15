"""Bind a reflection to the prompt prepared for one learning incident.

In external mode, stop and wait when external_reply returns None. For either
the returned text or a direct model message, call parse_changes before apply.
Use a fresh exchange directory when the prompt changes.
"""

from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path

from triage.holmes_io import parse_object


def parse_changes(text: str) -> dict:
    """Accept one reflection object, optionally wrapped in a complete JSON fence."""
    if not isinstance(text, str) or not text:
        raise ValueError("expected reflection text")
    payload = text.replace("\r\n", "\n").strip(" \t\r\n")
    if payload.startswith("```"):
        opening, _, rest = payload.partition("\n")
        payload, _, closing = rest.rpartition("\n")
        if opening.rstrip(" \t").lower() != "```json" or closing.lstrip(" \t") != "```":
            raise ValueError("invalid reflection fence")
    try:
        data = parse_object(payload)
        # Reject overflowing JSON exponents and lone surrogates before a writer
        # can change any SOP and then fail to serialize its log.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, RecursionError):
        raise ValueError("invalid reflection JSON") from None
    changes = data.get("changes")
    if (
        data.keys() - {"lesson", "changes"}
        or (data.get("lesson") is not None and not isinstance(data["lesson"], str))
        or not isinstance(changes, list)
        or not all(isinstance(change, dict) for change in changes)
    ):
        raise ValueError("invalid reflection structure")
    return data


def _unlinked(info: os.stat_result) -> bool:
    return not (
        stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _directory(folder: Path) -> None:
    for path in (*reversed(folder.parents), folder):
        try:
            info = path.lstat()
        except FileNotFoundError:
            path.mkdir(mode=0o700)
            info = path.lstat()
        if not _unlinked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("expected an unlinked reflection directory")


def _read(path: Path) -> str | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not _unlinked(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("expected an unlinked regular reflection file")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened) or opened.st_nlink != 1:
            raise ValueError("reflection file changed while opening")
        return stream.read().decode("utf-8")


def external_reply(folder: Path, sid: str, system: str, user: str, *, writer: str | None = None) -> str | None:
    """Prepare a missing prompt exclusively, or consume a reply for an exact saved prompt."""
    if (
        not isinstance(sid, str)
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid)
        or re.fullmatch(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", sid, re.IGNORECASE)
        or not isinstance(system, str)
        or not isinstance(user, str)
    ):
        raise ValueError("invalid reflection request")
    try:
        folder = folder.absolute()
        _directory(folder)
        prompt = folder / f"{sid}.prompt.md"
        expected = (system + "\n\n" + user + "\n").replace("\r\n", "\n")
        saved = _read(prompt)
        if saved is not None and saved.replace("\r\n", "\n") != expected:
            raise ValueError("saved reflection prompt differs from current input")
        reply = _read(folder / f"{sid}.response.json")
        if saved is None and reply is not None:
            raise ValueError("reflection reply has no saved prompt")
        if writer is not None:
            identity = folder / f"{sid}.writer.json"
            signature = json.dumps({"writer": writer}, ensure_ascii=False, sort_keys=True)
            known = _read(identity)
            if known is None and saved is None:
                with identity.open("xb") as stream:
                    stream.write(signature.encode("utf-8"))
            elif known != signature:
                raise ValueError("saved reflection writer missing or different")
        if saved is None:
            payload = expected.encode("utf-8")
            with prompt.open("xb") as stream:
                stream.write(payload)
        if reply is None:
            return None
        parse_changes(reply)
        return reply.strip(" \t\r\n")
    except UnicodeError:
        raise ValueError("invalid UTF-8 reflection data") from None
    except OSError:
        raise OSError("could not access reflection exchange") from None


def completed_reply(response) -> str:
    """Require a single completed, non-tool chat answer before reading JSON."""
    choices = getattr(response, "choices", None)
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("expected one completion")
    choice = choices[0]
    message = getattr(choice, "message", None)
    content = getattr(message, "content", None)
    if (
        getattr(choice, "finish_reason", None) != "stop"
        or getattr(message, "role", None) != "assistant"
        or getattr(message, "refusal", None) not in ("", None)
        or getattr(message, "function_call", None) is not None
        or getattr(message, "tool_calls", None) not in (None, [])
        or not isinstance(content, str)
    ):
        raise ValueError("incomplete reflection")
    return content
