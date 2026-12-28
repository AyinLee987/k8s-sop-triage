"""Replay two recorded kubectl streams through the verified Holmes log tool."""

from __future__ import annotations

import ast
import re
from datetime import datetime
from pathlib import Path
from subprocess import DEVNULL, PIPE, STDOUT, TimeoutExpired
from types import SimpleNamespace

from scripts import log_window_repro as pinned
from triage.log_precision import verified

_MARK = "BUSINESS_EXIT_2"
_COMMAND = [
    "kubectl",
    "logs",
    "receipt-sample",
    "-n",
    "fixture",
    "--all-containers=true",
    "--timestamps=true",
    "--prefix=true",
]
_OPTIONS = {
    "text": True,
    "timeout": 30,
    "check": False,
    "stdin": DEVNULL,
    "stdout": PIPE,
    "stderr": STDOUT,
}


def _instant(value):
    if type(value) is not str or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|\+00:00)", value
    ):
        raise ValueError("expected whole UTC seconds")
    return datetime.fromisoformat(value)


def _process(pages):
    def recorded(command, **options):
        previous = command == _COMMAND + ["--previous"]
        if (
            not (previous or command == _COMMAND)
            or options != _OPTIONS
            or any(type(options[k]) is not type(v) for k, v in _OPTIONS.items())
            or previous not in pages
        ):
            raise ValueError("unexpected or duplicate recorded command")
        page = pages.pop(previous)
        return SimpleNamespace(returncode=page["code"], stdout=page["out"])

    return SimpleNamespace(
        run=recorded,
        DEVNULL=DEVNULL,
        PIPE=PIPE,
        STDOUT=STDOUT,
        TimeoutExpired=TimeoutExpired,
    )


def _fetch(source, api, process):
    # The replay namespace supplies no live subprocess module.
    tree = ast.parse(verified(source)["kubernetes_logs.py"])
    (method,) = (
        fn
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "KubernetesLogsToolset"
        for fn in node.body
        if isinstance(fn, ast.FunctionDef) and fn.name == "_fetch_kubectl_logs"
    )
    env = dict(api.fetch_pod_logs.__globals__)
    env.update(KUBERNETES_LOGS_TIMEOUT_SECONDS=30, subprocess=process)
    module = ast.Module(body=[method], type_ignores=[])
    exec(compile(module, "kubernetes_logs.py", "exec", dont_inherit=True), env)  # noqa: S102
    return env["_fetch_kubectl_logs"]


def replay(source: Path, current: dict, previous: dict, start: str, end: str) -> dict:
    """Count the exit marker before filtering each stream and after merged display."""
    summary, _ = replay_display(source, current, previous, start, end)
    return summary


def replay_display(
    source: Path, current: dict, previous: dict, start: str, end: str, *, limit=20
):
    """Return the rendered text as well, for offline checks of lost current evidence."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("unsupported display limit")
    for page in (current, previous):
        if (
            type(page) is not dict
            or page.keys() != {"code", "out"}
            or type(page["code"]) is not int
            or type(page["out"]) is not str
        ):
            raise ValueError("invalid recording")
    instant = _instant(end)
    if _instant(start) >= instant:
        raise ValueError("expected a positive time window")

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    api = pinned._load(source)
    api.fetch_pod_logs.__globals__["datetime"] = Clock
    pages = {False: current, True: previous}
    pending = pages.copy()
    fetch = _fetch(source, api, _process(pending))
    params = api.FetchPodLogsParams(
        namespace="fixture",
        pod_name="receipt-sample",
        start_time=start,
        end_time=end,
        limit=limit,
    )
    tools = SimpleNamespace(
        _parse_kubectl_logs=lambda logs: api._parse_kubectl_logs(None, logs)
    )
    counts = {}

    def read(request, previous):
        result = fetch(tools, request, previous)
        if result.return_code != pages[previous]["code"]:
            raise ValueError("recorded status mismatch")
        counts[previous] = sum(log.content.count(_MARK) for log in result.logs)
        return result

    tools._fetch_kubectl_logs = read
    result = api.fetch_pod_logs(tools, params)
    # The upstream merger catches reader exceptions. Verify both reads here too.
    if pending or counts.keys() != pages.keys():
        raise ValueError("incomplete replay")
    displayed = getattr(result, "data", "") or ""
    return {
        "status": result.status,
        "code": getattr(result, "return_code", None),
        "current": counts[False],
        "previous": counts[True],
        "shown": displayed.count(_MARK),
    }, displayed
