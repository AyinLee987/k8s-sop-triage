"""Exercise product_inspect with real kubectl, two synthetic Pods and no cluster credentials."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import kubectl_log_replay as lab
from kubectl_log_replay import check
from test_product_page import DEFAULT_PRODUCT, PRODUCTS, REQUEST, page
from test_product_review import DETAIL, LIST, PRIVATE, events, log_bytes

PODS = ("frontend-abc123-z01", "frontend-abc123-z02")
API = "/api/v1/namespaces/boutique/pods"
EXPECTED = {
    "list": "list_rpc",
    "detail": "detail_rpc",
    "split": "unverified",
    "partial": "unverified",
    "masked": "unrecognized",
    "other_pod": "unverified",
}


@dataclass
class Trial:
    case: str
    session: str = ""
    lists: int = 0
    reads: list = field(default_factory=list)
    rejected: bool = False

    def body(self):
        html = page(self.session, ())
        if self.case in ("partial", "split"):
            # Exercise failures independent of which Pod kubectl visits first.
            return html.replace(
                "<b>Pod: </b>frontend-example", "Deployment details are still loading."
            ).encode()
        pod = "frontend-foreign" if self.case == "other_pod" else PODS[0]
        return html.replace("frontend-example", pod).encode()

    def request(self, path, query, cookie):
        if path == "/product/" + DEFAULT_PRODUCT:
            check(not self.session and not query, "repeated product request")
            session = SimpleCookie(cookie).get("shop_session-id")
            check(session and session.value.startswith("b05e0001-"), "wrong probe session")
            self.session = session.value
            return 200, "text/html; charset=utf-8", self.body()
        check(not cookie and self.session, "unexpected API request")
        if path == API:
            check(query.get("labelSelector") == ["app=frontend"], "unexpected selector")
            self.lists += 1
            items = []
            for index, name in enumerate(PODS, 1):
                pod = lab.Scene().pod()
                pod["metadata"].update(
                    name=name,
                    namespace="boutique",
                    uid=f"00000000-0000-4000-8000-{index:012}",
                    labels={"app": "frontend"},
                )
                pod["spec"]["containers"] = [{"name": n, "image": "fixture:v1"} for n in ("helper", "server")]
                pod["status"]["containerStatuses"][1]["name"] = "server"
                pod["status"]["containerStatuses"][0]["name"] = "helper"
                items.append(pod)
            return (
                200,
                "application/json",
                json.dumps({"apiVersion": "v1", "kind": "PodList", "items": items}).encode(),
            )
        names = [p for p in PODS if path == f"{API}/{p}/log"]
        check(len(names) == 1 and names[0] not in self.reads, "unexpected or repeated Pod read")
        check(query.pop("tailLines", ["-1"]) == ["-1"], "limited log tail")
        query.pop("timeout", None)
        check(query == {"container": ["server"], "sinceSeconds": ["60"]}, "wrong log options")
        self.reads.extend(names)
        first = len(self.reads) == 1
        # kubectl iterates a map. Always return a complete, convincing log before a failed stream.
        if self.case == "partial" and not first:
            return (
                403,
                "application/json",
                json.dumps(
                    {
                        "kind": "Status",
                        "apiVersion": "v1",
                        "status": "Failure",
                        "reason": "Forbidden",
                        "code": 403,
                        "message": PRIVATE,
                    }
                ).encode(),
            )
        rows = events(self.body(), DETAIL if self.case == "detail" else LIST)
        for row in rows:
            row["session"] = self.session
        if self.case == "masked":
            del rows[2]["error"]
        if self.case == "split":
            # Combined output would be a perfectly ordered match if the prefixes were stripped.
            rows = rows[:2] if first else rows[2:]
        elif self.case == "partial" or names[0] == PODS[0]:
            # Three later requests push the target out of the usual ten-line selector tail.
            for i in range(3):
                rows.extend({**e, "http.req.id": f"44444444-1111-4222-8333-{i:012}"} for e in events())
        else:
            rows = [
                {**e, "http.req.id": "55555555-1111-4222-8333-123456789012"} for e in events(error=DETAIL)
            ]
        # Home requests in the default manifest also produce this plain-text stdout line.
        prelude = b"env platform is either empty or invalid\n" if first else b""
        return 200, "text/plain", prelude + log_bytes(rows) + b"\n"


def handler(trial):
    class Handler(lab.handler(lab.Scene())):
        def parse_request(self):
            if super().parse_request() and self.command == "GET":
                return True
            trial.rejected = True
            return False

        def do_GET(self):
            url = urlsplit(self.path)
            try:
                check(
                    self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                    and "Authorization" not in self.headers
                    and not url.netloc
                    and not url.scheme,
                    "unexpected origin",
                )
                if url.path in ("/api", "/apis", "/api/v1"):
                    check("Cookie" not in self.headers, "probe cookie on discovery")
                    return super().do_GET()
                status, kind, data = trial.request(
                    url.path, parse_qs(url.query, keep_blank_values=True), self.headers.get("Cookie", "")
                )
            except ValueError:
                trial.rejected = True
                status, kind, data = 400, "text/plain", b"invalid synthetic request"
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def configure(root, address):
    env, _ = lab.isolated(root, address)
    config = Path(env["KUBECONFIG"])
    config.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [{"name": "lab", "cluster": {"server": address}}],
                "users": [{"name": "diag-agent", "user": {}}],
                "contexts": [
                    {
                        "name": "diag",
                        "context": {"cluster": "lab", "user": "diag-agent", "namespace": "tiktok-k8s-lab"},
                    }
                ],
                "current-context": "diag",
            }
        ),
        encoding="utf8",
    )
    return env, config


def attempt(binary, case):
    trial = Trial(case)
    with (
        TemporaryDirectory(prefix="inspect-local-") as tmp,
        ThreadingHTTPServer(("127.0.0.1", 0), handler(trial)) as server,
    ):
        root = Path(tmp).resolve()
        address = f"http://127.0.0.1:{server.server_port}"
        env, config = configure(root, address)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    str(HERE.parent / "scripts/product_inspect.py"),
                    "--sandbox",
                    "--base-url",
                    address,
                    "--expected-cards",
                    "4",
                    "--diag-kubeconfig",
                    str(config),
                    "--kubectl",
                    str(binary),
                ],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=25,
                check=False,
            )
        finally:
            server.shutdown()
            thread.join()
        check(
            not trial.rejected and trial.session and trial.lists == 1 and set(trial.reads) == set(PODS),
            "incomplete or unexpected reads",
        )
        check(proc.returncode == 1 and not proc.stderr, "unexpected exit or diagnostics")
        result = json.loads(proc.stdout)
        text = json.dumps(result, ensure_ascii=False).replace("\\\\", "\\")
        for secret in (
            PRIVATE,
            REQUEST,
            trial.session,
            DEFAULT_PRODUCT,
            *PRODUCTS,
            *PODS,
            "frontend-foreign",
            "http.req.",
            "2025-03-01",
            "Sample item",
            "shop_session",
            str(config),
            config.as_posix(),
            "44444444-1111-4222-8333-",
            "55555555-1111-4222-8333-",
        ):
            check(secret not in text, "raw evidence in output")
        check(
            result["probe"]["status"] == "violation" and result["probe"]["visible_cards"] == 0,
            "page verdict changed",
        )
        check(result["stage"] == EXPECTED[case], "wrong evidence stage")
        expected_line = None
        if case not in ("split", "partial", "other_pod"):
            expected_line = 4 if trial.reads[0] == PODS[0] else 8
        check(result["warning_line"] == expected_line, "shifted citation")
        return result["stage"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubectl", type=Path, required=True)
    binary = parser.parse_args().kubectl
    check(
        binary.is_absolute() and binary.is_file() and binary.name.lower() in ("kubectl", "kubectl.exe"),
        "provide an absolute path to kubectl",
    )
    print(json.dumps({case: attempt(binary, case) for case in EXPECTED}, sort_keys=True))
