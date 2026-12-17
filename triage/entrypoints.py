"""Public startup vocabulary for the lab. Never preserve an arbitrary command prefix."""

from __future__ import annotations

import re

from triage.config_privacy import HIDDEN

WORKER = ("python", "-m", "app.worker")
WEB = (
    ("python", "-m", "uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"),
    ("uvicorn", "application"),
)
_REDIS = ("redis-server", "/etc/redis-config/redis.conf")
_VERSION = r"python[23](?:\.[0-9]{1,2})?"
_MODULE = re.compile(r"app\.(?:workers?|api)(?:_main)?")
_MISSING = re.compile(
    rf'(?:failed to create containerd task: )?(exec: "{_VERSION}": executable file not found in \$PATH)'
)


def _public_worker(command):
    if command == WORKER or command in WEB:
        return True
    if len(command) != 3 or command[1] != "-m":
        return False
    program, _, module = command
    if program == "python":
        return bool(_MODULE.fullmatch(module))
    return module == WORKER[2] and bool(re.fullmatch(_VERSION, program))


def summary(container):
    """Check both vectors before emitting either. An omitted vector is not a known default."""
    command, args = container.get("command"), container.get("args")
    if command in (None, []) and args in (None, []):
        return {}
    if (
        container.get("name") == "worker"
        and args in (None, [])
        and isinstance(command, list)
        and len(command) <= 8
        and all(isinstance(s, str) for s in command)
        and _public_worker(tuple(command))
    ):
        return {"command": list(command)}
    if container.get("name") == "redis" and command in (None, []) and args == list(_REDIS):
        return {"args": list(_REDIS)}
    return {
        "entrypoint_hidden": True,
        "has_command": command not in (None, []),
        "has_args": args not in (None, []),
    }


def waiting(container, state):
    """Match the entire message before any truncation, including for the overview."""
    message = state.get("message")
    if message in (None, ""):
        return ""
    if (
        container == "worker"
        and state.get("reason") in ("RunContainerError", "StartError", "CreateContainerError")
        and isinstance(message, str)
        and (match := _MISSING.fullmatch(message))
    ):
        return match[1]
    return HIDDEN
