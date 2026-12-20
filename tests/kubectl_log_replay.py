"""Optional, credential-free real kubectl smoke test against a read-only loopback fixture."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

NS = "fixture"
POD = "worker-123abc-p1"
PATH = f"/api/v1/namespaces/{NS}/pods/{POD}"
NAMES = ("worker", "helper")
STAMP = "2026-10-01T10:00:00Z"


def check(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass
class Scene:
    default: str | None = None
    reverse: bool = False
    status_reverse: bool = False
    failed: str | None = None
    reads: list = field(default_factory=list)
    rejected: bool = False

    def pod(self):
        meta = {"name": POD, "namespace": NS, "uid": "00000000-0000-0000-0000-000000000001"}
        if self.default:
            meta["annotations"] = {"kubectl.kubernetes.io/default-container": self.default}
        declared = NAMES[::-1] if self.reverse else NAMES
        statuses = NAMES[::-1] if self.status_reverse else NAMES
        return {
            "kind": "Pod",
            "apiVersion": "v1",
            "metadata": meta,
            "spec": {"containers": [{"name": n, "image": "fixture:v1"} for n in declared]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {
                        "name": n,
                        "ready": True,
                        "restartCount": int(n != self.failed),
                        "state": {"running": {}},
                    }
                    for n in statuses
                ],
            },
        }

    def log(self, query):
        q = parse_qs(query, keep_blank_values=True, strict_parsing=True)
        check(q.pop("timeout", ["4s"]) == ["4s"], "unexpected request timeout")
        check(not q.keys() - {"container", "previous", "timestamps", "tailLines"}, "unexpected log options")
        check(all(len(v) == 1 for v in q.values()), "duplicate log options")
        name = q.get("container", [""])[0]
        check(name in NAMES, "client did not select a container")
        previous = q.get("previous", ["false"]) == ["true"]
        self.reads.append((name, previous, q.get("tailLines"), q.get("timestamps")))
        if previous and name == self.failed:
            return 400, {
                "apiVersion": "v1",
                "kind": "Status",
                "status": "Failure",
                "reason": "BadRequest",
                "message": f'previous terminated container "{name}" in pod "{POD}" not found',
                "code": 400,
            }
        stamp = STAMP + " " if q.get("timestamps") == ["true"] else ""
        return 200, stamp + marker(name, previous) + "\n"


def marker(name, previous):
    return f"{name}-" + ("past" if previous else "now")


def handler(scene):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            payloads = {
                "/api": {"kind": "APIVersions", "versions": ["v1"]},
                "/apis": {"kind": "APIGroupList", "groups": []},
                "/api/v1": {
                    "kind": "APIResourceList",
                    "groupVersion": "v1",
                    "resources": [
                        {
                            "name": "pods",
                            "singularName": "pod",
                            "namespaced": True,
                            "kind": "Pod",
                            "verbs": ["get", "list"],
                        }
                    ],
                },
                PATH: scene.pod(),
            }
            status = 200
            if (
                self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                or "Authorization" in self.headers
                or "Cookie" in self.headers
                or url.netloc
                or url.scheme
            ):
                status, body = 403, {}
            elif url.path in payloads:
                body = payloads[url.path]
            elif url.path == PATH + "/log":
                try:
                    status, body = scene.log(url.query)
                except ValueError:
                    status, body = 422, {}
            else:
                status, body = 404, {}
            if status not in (200, 400):
                scene.rejected = True
            raw = isinstance(body, str)
            data = (body if raw else json.dumps(body)).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain" if raw else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def isolated(root, server):
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [{"name": "fixture", "cluster": {"server": server}}],
                "contexts": [
                    {"name": "fixture", "context": {"cluster": "fixture", "user": "empty", "namespace": NS}}
                ],
                "users": [{"name": "empty", "user": {}}],
                "current-context": "fixture",
            }
        ),
        encoding="utf-8",
    )
    env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
    env.update(
        {
            k: str(root)
            for k in (
                "HOME",
                "USERPROFILE",
                "APPDATA",
                "LOCALAPPDATA",
                "TEMP",
                "TMP",
                "TMPDIR",
                "XDG_CONFIG_HOME",
                "XDG_CACHE_HOME",
            )
        }
    )
    env.update(KUBECONFIG=str(config), NO_PROXY="127.0.0.1", KUBECTL_KUBERC="false")
    flags = [
        "--kubeconfig",
        str(config),
        "--cache-dir",
        str(root / "cache"),
        "--server",
        server,
        "--context",
        "fixture",
        "--request-timeout=4s",
    ]
    return env, flags


@contextmanager
def endpoint(binary):
    binary = Path(binary)
    check(
        binary.is_absolute() and binary.is_file() and binary.name.lower() in ("kubectl.exe", "kubectl"),
        "provide an absolute path to kubectl",
    )
    scene = Scene()
    with (
        TemporaryDirectory(prefix="sop-kubectl-") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), handler(scene)) as server,
    ):
        root = Path(tmp).resolve()
        env, flags = isolated(root, f"http://127.0.0.1:{server.server_port}")
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()

        def invoke(previous=False, *, named=None, all_streams=False, ignore=False):
            scene.reads.clear()
            check(named in (*NAMES, None) and not (all_streams and named), "invalid case")
            args = ["logs", POD, "-n", NS]
            if all_streams:
                args.extend(["--all-containers=true", "--timestamps=true", "--prefix=true"])
            else:
                args.append("--tail=60")
                if named:
                    args.extend(["-c", named])
            if previous:
                args.append("--previous")
            if ignore:
                args.append("--ignore-errors=true")
            proc = subprocess.run(
                [str(binary), *flags, *args],
                cwd=root,
                env=env,
                timeout=8,
                check=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT if all_streams else subprocess.PIPE,
                encoding="utf-8",
            )
            check(not scene.rejected and scene.reads, "client did not reach the expected loopback log route")
            return proc

        try:
            yield scene, invoke
        finally:
            server.shutdown()
            thread.join()


def run(binary):
    default_counts = Counter()
    totals = Counter()
    with endpoint(binary) as (scene, invoke):
        for reverse, status, annotation, previous, named in product(
            (False, True),
            (False, True),
            (None, "worker", "helper", "absent"),
            (False, True),
            (None, "worker"),
        ):
            scene.reverse, scene.status_reverse, scene.default = reverse, status, annotation
            p = invoke(previous, named=named)
            target = named or (
                annotation if annotation in NAMES else scene.pod()["spec"]["containers"][0]["name"]
            )
            check(scene.reads == [(target, previous, ["60"], None)], "wrong log query")
            check(p.returncode == 0 and p.stdout.strip() == marker(target, previous), "wrong returned stream")
            default_counts[("named_" if named else "default_") + target] += 1

        scene.default = None
        for reverse, previous in product((False, True), repeat=2):
            scene.reverse = reverse
            p = invoke(previous, all_streams=True)
            check(
                p.returncode == 0
                and len(scene.reads) == 2
                and all(marker(n, previous) in p.stdout for n in NAMES),
                "incomplete successful pair",
            )
            totals["complete"] += 1
        for reverse, failed in product((False, True), NAMES):
            scene.reverse, scene.failed = reverse, failed
            survivor = next(n for n in NAMES if n != failed)
            p = invoke(True, named=survivor)
            check(
                p.returncode == 0 and p.stdout.strip() == marker(survivor, True),
                "unavailable positive control",
            )
            totals["named_survivor"] += 1
            for ignore in (False, True):
                for _ in range(4):
                    p = invoke(True, all_streams=True, ignore=ignore)
                    check(all(r[1:] == (True, None, ["true"]) for r in scene.reads), "wrong previous query")
                    check(
                        f'previous terminated container "{failed}"' in p.stdout, "missing synthetic failure"
                    )
                    included = marker(survivor, True) in p.stdout
                    check(included == (len(scene.reads) == 2), "unexpected partial stream")
                    if ignore:
                        check(p.returncode == 0 and included, "ignore-errors did not preserve both outputs")
                        totals["ignore_mixed"] += 1
                    else:
                        check(p.returncode != 0, "missing previous must fail the read")
                        totals["failed_with_lines" if included else "failed_before_lines"] += 1
    return {"selection": dict(default_counts), "all_containers": dict(totals)}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1]), sort_keys=True))
