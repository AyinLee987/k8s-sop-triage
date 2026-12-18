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


def failed_worker(meta, spec, status):
    """Bind one public startup command to the failing Pod, independently of the Deployment."""
    if (
        status.get("name") != "worker"
        or status.get("ready") is not False
        or type(status.get("restartCount")) is not int
        or (status["restartCount"] == 0 and status.get("lastState") != {})
        or set(status.get("state", {})) != {"waiting"}
        or meta.get("deletionTimestamp")
    ):
        return None
    owners = meta.get("ownerReferences")
    containers = spec.get("containers")
    if not (
        isinstance(owners, list)
        and len(owners) == 1
        and isinstance(owners[0], dict)
        and isinstance(containers, list)
        and len(containers) == 1
        and isinstance(containers[0], dict)
    ):
        return None
    owner = owners[0]
    parent = owner.get("name")
    pod = meta.get("name")
    if (
        owner.get("kind") != "ReplicaSet"
        or owner.get("controller") is not True
        or not isinstance(parent, str)
        or not re.fullmatch(r"worker-[a-z0-9]+", parent)
        or not isinstance(pod, str)
        or not pod.startswith(parent + "-")
        or containers[0].get("name") != "worker"
    ):
        return None
    command = summary(containers[0]).get("command")
    # A default or web entry is never a missing module or interpreter under this policy.
    if command and tuple(command) != WORKER and tuple(command) not in WEB:
        return command
    return None


def worker_delay(meta, spec):
    """A public literal on a single worker process. Do not infer it from an envFrom source."""
    refs = meta.get("ownerReferences")
    containers = spec.get("containers")
    if (
        not str(meta.get("name")).startswith("worker-")
        or meta.get("deletionTimestamp") is not None
        or not isinstance(refs, list)
        or len(refs) != 1
        or not isinstance(refs[0], dict)
        or refs[0].get("kind") != "ReplicaSet"
        or refs[0].get("controller") is not True
        or not isinstance(containers, list)
        or len(containers) != 1
        or not isinstance(containers[0], dict)
    ):
        return {}
    worker = containers[0]
    env = worker.get("env")
    if (
        worker.get("name") != "worker"
        or worker.get("command") != list(WORKER)
        or worker.get("args") not in (None, [])
        or not isinstance(env, list)
        or not all(isinstance(row, dict) for row in env)
    ):
        return {}
    entries = [row for row in env if row.get("name") == "PROCESSING_DELAY_MS"]
    if len(entries) != 1 or set(entries[0]) != {"name", "value"}:
        return {}
    value = entries[0]["value"]
    if not isinstance(value, str) or not re.fullmatch(r"[5-9][0-9]{3}|10000", value):
        return {}
    resources = worker.get("resources")
    limits = resources.get("limits") if isinstance(resources, dict) else None
    if not isinstance(limits, dict) or limits.get("cpu") != "500m":
        return {}
    return {"worker_delay_ms": int(value)}
