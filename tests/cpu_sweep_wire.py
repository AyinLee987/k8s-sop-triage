"""Run real kubectl against one ephemeral, credential-free Deployment, never a cluster."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

from kubectl_log_replay import check, isolated

from triage.holmes_io import parse_json
from triage.kube import KubeResult

_PATH = "/apis/apps/v1/namespaces/boutique/deployments/cartservice"
_BASE = "/spec/template/spec/containers/1"
_CPU = {_BASE + "/resources/" + k + "/cpu" for k in ("limits", "requests")}
_REQUIRED = {"/metadata/uid", "/metadata/resourceVersion", _BASE + "/name", *_CPU}
_VERSION = {"groupVersion": "apps/v1", "version": "v1"}
_DISCOVERY = {
    "/api": {"kind": "APIVersions", "versions": ["v1"]},
    "/api/v1": {"kind": "APIResourceList", "groupVersion": "v1", "resources": []},
    "/apis": {
        "kind": "APIGroupList",
        "groups": [{"name": "apps", "versions": [_VERSION], "preferredVersion": _VERSION}],
    },
    "/apis/apps/v1": {
        "kind": "APIResourceList",
        "groupVersion": "apps/v1",
        "resources": [
            {
                "name": "deployments",
                "singularName": "deployment",
                "namespaced": True,
                "kind": "Deployment",
                "verbs": ["get", "patch"],
            }
        ],
    },
}


def _container(name, limit, request):
    return {
        "name": name,
        "image": "fixture:v1",
        "resources": {"limits": {"cpu": limit, "memory": "128Mi"}, "requests": {"cpu": request}},
    }


class _State:
    def __init__(self):
        self.patch = []
        self.rejected = False
        self.pending = False
        self.obj = {
            "apiVersion": "apps/v1",
            "kind": "Deployment",
            "metadata": {
                "namespace": "boutique",
                "name": "cartservice",
                "uid": "demo-cart",
                "generation": 7,
                "resourceVersion": "101",
                "annotations": {"deployment.kubernetes.io/revision": "4"},
            },
            "spec": {
                "replicas": 1,
                "selector": {"matchLabels": {"app": "cartservice"}},
                "template": {
                    "metadata": {"labels": {"app": "cartservice"}},
                    "spec": {
                        "containers": [
                            _container("log-shipper", "20m", "5m"),
                            _container("server", "300m", "50m"),
                        ],
                        "initContainers": [_container("bootstrap", "90m", "40m")],
                    },
                },
            },
        }

    def _bump(self):
        meta = self.obj["metadata"]
        meta["generation"] += 1
        meta["resourceVersion"] = str(int(meta["resourceVersion"]) + 1)

    def current(self):
        # Model the controller's separate revision update after a template change.
        if self.pending:
            self._bump()
            annotations = self.obj["metadata"]["annotations"]
            key = "deployment.kubernetes.io/revision"
            annotations[key] = str(int(annotations[key]) + 1)
            self.pending = False
        return self.obj

    def apply(self, ops):
        """Only the CPU test/replace subset. Validate a copy before committing either change."""
        check(type(ops) is list, "expected JSON Patch")
        self.patch.append(ops)
        checked, changed = set(), set()
        candidate = deepcopy(self.obj)
        check(candidate["spec"]["template"]["spec"]["containers"][1]["name"] == "server", "moved target")
        for op in ops:
            check(type(op) is dict and op.keys() == {"op", "path", "value"}, "invalid operation")
            path, value = op["path"], op["value"]
            check(path in _REQUIRED or path == "/metadata/generation", "outside fixture")
            dest = candidate
            *parts, leaf = path[1:].split("/")
            for key in parts:
                dest = dest[int(key)] if isinstance(dest, list) else dest[key]
            if op["op"] == "test":
                check(not changed and path not in checked, "unexpected test order")
                check(type(value) is type(dest[leaf]) and value == dest[leaf], "precondition failed")
                checked.add(path)
            else:
                check(
                    op["op"] == "replace" and path in _CPU - changed and _REQUIRED <= checked, "unsafe patch"
                )
                check(type(value) is str and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?m?", value), "bad CPU")
                dest[leaf] = value
                changed.add(path)
        check(changed == _CPU, "incomplete update")
        self.obj = candidate
        self._bump()
        self.pending = True
        return self.obj


def _handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _handle(self):
            try:
                url = urlsplit(self.path)
                check(
                    not url.netloc
                    and not url.scheme
                    and self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                    and "Authorization" not in self.headers
                    and "Cookie" not in self.headers,
                    "unexpected client",
                )
                if self.command == "GET":
                    body = state.current() if url.path == _PATH else _DISCOVERY[url.path]
                else:
                    check(
                        url.path == _PATH
                        and self.headers.get_content_type() == "application/json-patch+json",
                        "unexpected patch",
                    )
                    size = int(self.headers["Content-Length"])
                    check(0 < size <= 16384, "bad patch length")
                    body = state.apply(parse_json(self.rfile.read(size)))
                status = 200
            except (ValueError, TypeError, KeyError, IndexError):
                state.rejected = True
                status = 422
                body = {
                    "kind": "Status",
                    "apiVersion": "v1",
                    "status": "Failure",
                    "message": "fixture rejected request",
                    "code": status,
                }
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_PATCH = _handle

    return Handler


def _validate(args):
    """Do not let a caller override isolation flags or select another resource."""
    rest = list(args)
    for pair in (["-n", "boutique"], ["-o", "json"]):
        pos = rest.index(pair[0])
        check(rest[pos : pos + 2] == pair, "unexpected namespace or output")
        del rest[pos : pos + 2]
    if rest[1:3] == ["deployment", "cartservice"]:
        rest[1:3] = ["deployment/cartservice"]
    if rest == ["get", "deployment/cartservice"]:
        return
    check(rest[:2] == ["patch", "deployment/cartservice"], "unsupported command")
    rest = rest[2:]
    if "--type=json" in rest:
        rest.remove("--type=json")
    else:
        pos = rest.index("--type")
        check(rest[pos : pos + 2] == ["--type", "json"], "expected json")
        del rest[pos : pos + 2]
    check(len(rest) == 2 and rest[0] in ("-p", "--patch") and rest[1].startswith("["), "invalid patch")


@contextmanager
def simulation(binary):
    binary = Path(binary)
    check(
        binary.is_absolute() and binary.is_file() and binary.name.lower() in ("kubectl", "kubectl.exe"),
        "kubectl path",
    )
    state = _State()
    with (
        TemporaryDirectory(prefix="cpu-wire-") as tmp,
        HTTPServer(("127.0.0.1", 0), _handler(state)) as server,
    ):
        root = Path(tmp).resolve()
        env, flags = isolated(root, f"http://127.0.0.1:{server.server_port}")

        class Runner:
            def run(self, args, timeout=30):
                args = tuple(args)
                _validate(args)
                try:
                    p = subprocess.run(
                        [str(binary), *flags, *args],
                        env=env,
                        cwd=root,
                        capture_output=True,
                        text=True,
                        encoding="utf8",
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    return KubeResult(False, "", "timed out", -1, timed_out=True)
                return KubeResult(p.returncode == 0, p.stdout, p.stderr, p.returncode)

        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield Runner(), state
        finally:
            server.shutdown()
            thread.join()


def verify(binary):
    """Only GET and PATCH go over the wire. Model a successful rollout wait locally."""
    from triage.cpu_sweep import Calibration
    from triage.kube import FakeRunner

    with simulation(binary) as (wire, state):

        def run(args):
            if args[2:5] == ["rollout", "status", "deployment/cartservice"]:
                return KubeResult(True, "")
            return wire.run(args)

        original = deepcopy(state.obj["spec"])
        with Calibration(FakeRunner(run), "cartservice") as sweep:
            sweep.apply("25m")
            check(sweep.verify().values == ("25m", "25m"), "wrong target")
        check(not state.rejected and len(state.patch) == 2 and state.obj["spec"] == original, "restore")
        checks = [
            next(op["value"] for op in patch if op["path"] == "/metadata/resourceVersion")
            for patch in state.patch
        ]
        check(checks == ["101", "103"], "stale version")
        conflict = wire.run(
            [
                "-n",
                "boutique",
                "patch",
                "deployment/cartservice",
                "--type=json",
                "-p",
                json.dumps(state.patch[0]),
                "-o",
                "json",
            ]
        )
        check(not conflict.ok and state.rejected and state.obj["spec"] == original, "stale patch succeeded")
        return {
            "writes": 2,
            "stale_rejected": 1,
            "restored": True,
            "versions": checks + [state.obj["metadata"]["resourceVersion"]],
        }


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(allow_abbrev=False)
    cli.add_argument("--kubectl", required=True, type=Path)
    print(json.dumps(verify(cli.parse_args().kubectl), sort_keys=True))
