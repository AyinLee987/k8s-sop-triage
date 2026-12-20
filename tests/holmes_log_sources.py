"""Pass recorded loopback processes to the verified Holmes parser, filter, merge, and formatter."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import kubectl_log_replay as lab

from scripts import log_window_repro as pinned
from triage import log_observer, log_precision

check = lab.check


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat("2026-10-01T11:00:00+00:00").astimezone(tz)


def recorded_fetch(source, api):
    """Load only the pinned method. Its process interface can only return our two recordings."""
    tree = ast.parse(log_precision.verified(source)["kubernetes_logs.py"])
    (method,) = (
        fn
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "KubernetesLogsToolset"
        for fn in node.body
        if isinstance(fn, ast.FunctionDef) and fn.name == "_fetch_kubectl_logs"
    )
    module = ast.Module(body=[method], type_ignores=[])
    env = dict(api.fetch_pod_logs.__globals__)
    env.update(KUBERNETES_LOGS_TIMEOUT_SECONDS=30, subprocess=None)
    exec(compile(module, "kubernetes_logs.py", "exec", dont_inherit=True), env)  # noqa: S102 - verified method
    return env["_fetch_kubectl_logs"]


def process_interface(pages):
    def recorded(command, **kwargs):
        expected = [
            "kubectl",
            "logs",
            lab.POD,
            "-n",
            lab.NS,
            "--all-containers=true",
            "--timestamps=true",
            "--prefix=true",
        ]
        previous = command == expected + ["--previous"]
        check(previous or command == expected, "unexpected pinned request")
        check(
            kwargs
            == {
                "text": True,
                "timeout": 30,
                "check": False,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
            },
            "unexpected stream selection",
        )
        return pages[previous]

    return SimpleNamespace(
        run=recorded,
        DEVNULL=subprocess.DEVNULL,
        PIPE=subprocess.PIPE,
        STDOUT=subprocess.STDOUT,
        TimeoutExpired=subprocess.TimeoutExpired,
    )


def session(source):
    api = pinned._load(source)
    api.fetch_pod_logs.__globals__["datetime"] = Clock
    fetch = recorded_fetch(source, api)
    params = api.FetchPodLogsParams(
        namespace=lab.NS,
        pod_name=lab.POD,
        start_time="2026-10-01T09:00:00Z",
        end_time="2026-10-01T11:00:00Z",
        limit=20,
    )
    return api, fetch, params


def replay(session, pages):
    api, fetch, params = session
    fetch = log_observer._local(fetch, subprocess=process_interface(pages))
    tools = SimpleNamespace(_parse_kubectl_logs=lambda logs: api._parse_kubectl_logs(None, logs))
    reads = {}

    def read(request, previous):
        result = fetch(tools, request, previous)
        check(result.return_code == pages[previous].returncode, "pinned method did not consume recording")
        reads[previous] = result
        return result

    tools._fetch_kubectl_logs = read
    result = api.fetch_pod_logs(tools, params)
    check(reads.keys() == {True, False} and result.status in ("success", "no_data"), "incomplete merge")
    return result, reads


def capture(scene, invoke, previous, names, failed=None):
    original = scene.log
    scene.failed = failed

    def emit(query):
        status, body = original(query)
        if status != 200:
            return status, body
        name, old, _, timestamps = scene.reads[-1]
        check(old is previous and timestamps == ["true"], "wrong stream")
        if name not in names:
            return 200, ""
        return 200, lab.STAMP + " " + ("PRIOR" if previous else "CURRENT") + "\n"

    scene.log = emit
    try:
        proc = invoke(previous, all_streams=True)
    finally:
        scene.log = original
    check((proc.returncode != 0) == bool(failed), "unexpected process status")
    return proc


def display(result):
    return vars(result)


def run(binary, source):
    tool = session(source)
    counts = Counter()
    with lab.endpoint(binary) as (scene, invoke):
        for reverse, failed in product((False, True), lab.NAMES):
            scene.reverse = reverse
            other = next(name for name in lab.NAMES if name != failed)
            blank = capture(scene, invoke, True, ())
            mixed = capture(scene, invoke, True, (other,), failed)
            prior = capture(scene, invoke, True, (other,))
            switched = capture(scene, invoke, True, (failed,))
            pair = capture(scene, invoke, True, lab.NAMES)
            for current_names in (lab.NAMES, (other,), ()):
                current = capture(scene, invoke, False, current_names)
                x, reads = replay(tool, {False: current, True: mixed})
                y, control = replay(tool, {False: current, True: blank})
                check(
                    reads[True].error and not reads[True].logs and not control[True].error,
                    "wrong prior state",
                )
                check("PRIOR" not in x.data and x.return_code == 0, "failed stream retained")
                check(x.status == ("success" if current_names else "no_data"), "unexpected current state")
                counts["failure_pairs"] += 1
                counts["same_as_empty"] += int(display(x) == display(y))
                counts[x.status] += 1
                counts["empty_wording"] += int("No logs found for this pod" in x.data)
                z, _ = replay(tool, {False: current, True: prior})
                check(z.status == "success" and "PRIOR" in z.data, "positive history control")
                counts["valid_prior"] += 1
                if len(current_names) == 1:
                    w, seen = replay(tool, {False: current, True: switched})
                    check(
                        seen[True].logs[0].container != seen[False].logs[0].container, "stream did not change"
                    )
                    counts["switched"] += 1
                    counts["same_as_one"] += int(display(w) == display(z))
                    counts["unlabelled"] += int(
                        "Multiple containers" not in w.data and lab.POD + "/" not in w.data
                    )
                    multi, _ = replay(tool, {False: current, True: pair})
                    check(
                        "Multiple containers" in multi.data
                        and all(lab.POD + "/" + name in multi.data for name in lab.NAMES),
                        "multi control",
                    )
                    counts["multi_labelled"] += 1
    return dict(counts)


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1], Path(sys.argv[2])), sort_keys=True))
