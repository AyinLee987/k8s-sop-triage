"""Print fixed, synthetic Service rows with kubectl against an isolated loopback test API.

Run only to regenerate the small JSON fixture. No client config, real cluster,
history, user-defined arguments or server-provided links are accepted.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from http.server import BaseHTTPRequestHandler, HTTPServer
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit

NAMES = ("shippingservice", "paymentservice")
PATH = "/api/v1/namespaces/boutique/services"
COLUMNS = {
    "original": "NAME:.metadata.name,PORT:[.spec.ports[].port],TYPE:.spec.type,APP:[.spec.selector.app]",
    "selector": "NAME:.metadata.name,PORT:.spec.ports[*].port,TYPE:.spec.type,APP:.spec.selector.app",
    "label": "NAME:.metadata.name,PORT:.spec.ports[*].port,TYPE:.spec.type,APP:.metadata.labels.app",
}
DISCOVERY = {
    "/api": {"kind": "APIVersions", "apiVersion": "v1", "versions": ["v1"]},
    "/apis": {"kind": "APIGroupList", "apiVersion": "v1", "groups": []},
    "/api/v1": {
        "kind": "APIResourceList",
        "apiVersion": "v1",
        "groupVersion": "v1",
        "resources": [
            {
                "name": "services",
                "namespaced": True,
                "kind": "Service",
                "singularName": "service",
                "verbs": ["get", "list"],
            }
        ],
    },
}


def _service(name, selector, label):
    return {
        "kind": "Service",
        "apiVersion": "v1",
        "metadata": {"namespace": "boutique", "name": name, "labels": {"app": label}},
        "spec": {
            "type": "ClusterIP",
            "selector": {"app": selector},
            "ports": [{"name": "grpc", "port": 50051, "targetPort": 50051, "protocol": "TCP"}],
        },
    }


class API(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path in DISCOVERY:
            data = DISCOVERY[url.path]
        elif url.path == PATH:
            query = parse_qs(url.query, keep_blank_values=True)
            name = self.server.name
            expected = ["metadata.name=" + name] if name else None
            if query.get("fieldSelector") != expected or query.keys() - {"fieldSelector", "timeout", "limit"}:
                self.server.errors.append("unexpected scope")
                self.send_error(400)
                return
            rows = [row for row in self.server.rows if not name or row["metadata"]["name"] == name]
            self.server.reads.append(len(rows))
            data = {"apiVersion": "v1", "kind": "ServiceList", "items": rows}
        else:
            self.server.errors.append("unexpected route")
            self.send_error(404)
            return
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _client(server, folder):
    exe = shutil.which("kubectl")
    if not exe:
        raise RuntimeError("kubectl v1.36.1 required")
    endpoint = f"http://127.0.0.1:{server.server_port}"
    config = folder / "test-config.json"
    config.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [{"name": "test", "cluster": {"server": endpoint}}],
                "contexts": [{"name": "test", "context": {"cluster": "test", "user": "empty"}}],
                "current-context": "test",
                "users": [{"name": "empty", "user": {}}],
            }
        ),
        encoding="utf8",
    )
    env = {k: os.environ[k] for k in ("SystemRoot", "SYSTEMROOT", "WINDIR") if k in os.environ}
    env.update(
        HOME=str(folder),
        USERPROFILE=str(folder),
        KUBECONFIG=str(config),
        NO_PROXY="127.0.0.1",
        TMP=str(folder),
        TEMP=str(folder),
    )

    def invoke(*args):
        cmd = [
            exe,
            "--kubeconfig",
            str(config),
            "--server",
            endpoint,
            "--cache-dir",
            str(folder / "cache"),
            "--request-timeout=3s",
            *args,
        ]
        return subprocess.run(
            cmd,
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf8",
            timeout=8,
            check=False,
        )

    version = invoke("version", "--client", "-o", "json")
    if version.returncode or json.loads(version.stdout)["clientVersion"]["gitVersion"] != "v1.36.1":
        raise RuntimeError("kubectl v1.36.1 required")
    return invoke


def _run(server, invoke):
    def read(name, kind):
        server.name = name
        server.reads = []
        select = ["--field-selector", "metadata.name=" + name] if name else []
        call = invoke("get", "services", "-n", "boutique", *select, "-o", "custom-columns=" + COLUMNS[kind])
        if server.errors or server.reads != [1 if name else 2]:
            raise RuntimeError(f"unexpected local query {server.errors} {server.reads}")
        if kind == "original":
            if call.returncode != 1 or call.stderr.strip() != "error: invalid array index .spec.ports[":
                raise RuntimeError("unexpected diagnostic")
        elif call.returncode or call.stderr:
            raise RuntimeError("failed to print a fixed Service")
        return {"stdout": call.stdout, "stderr": call.stderr}

    data = {"client": "v1.36.1", "columns": COLUMNS, "cases": []}
    for changed in product((False, True), repeat=2):
        server.rows = [
            _service(name, NAMES[1 - i] if changed[i] else name, name) for i, name in enumerate(NAMES)
        ]
        pages = {n: {kind: read(n, kind) for kind in COLUMNS} for n in NAMES}
        data["cases"].append(
            {
                "selectors": [r["spec"]["selector"]["app"] for r in server.rows],
                "pages": pages,
                "both": read(None, "selector"),
            }
        )
    server.rows = [_service(n, n, NAMES[1 - i]) for i, n in enumerate(NAMES)]
    data["changed_labels"] = {k: read(None, k) for k in ("label", "selector")}
    return data


def _isolated(render, *, handler=API):
    with TemporaryDirectory() as tmp, HTTPServer(("127.0.0.1", 0), handler) as server:
        server.errors = []
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            return render(server, _client(server, Path(tmp)))
        finally:
            server.shutdown()
            worker.join()


def generate():
    return _isolated(_run)


if __name__ == "__main__":
    print(json.dumps(generate(), indent=2))
