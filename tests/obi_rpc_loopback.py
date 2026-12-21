"""Optional native test. Build an isolated local TSDB, query it and verify the CLI."""

from __future__ import annotations

import argparse
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

_COMMAND = [
    sys.executable,
    "-B",
    "-I",
    "-S",
    str(Path(__file__).resolve().parents[1] / "scripts/obi_rpc_review.py"),
]


def fixture(at):
    # Scraped counter data only. The two frontend replicas produce identical
    # selected buckets despite being on opposite sides of the 180 ms cutoff.
    groups = [
        ("client", "frontend", "a", "GetProduct", "OK", 110),
        ("client", "frontend", "b", "GetProduct", "OK", 220),
        ("client", "checkoutservice", "a", "GetProduct", "OK", 320),
        ("client", "recommendationservice", "a", "ListProducts", "OK", 250),
        ("client", "recommendationservice", "a", "ListProducts", "UNAVAILABLE", 10),
        ("server", "productcatalogservice", "a", "GetProduct", "OK", 5),
        ("server", "recommendationservice", "a", "ListRecommendations", "OK", 275),
        ("client", "frontend", "a", "_OTHER", "OK", 7),
        ("client", "frontend", "a", "SearchProducts", "OK", 7),
    ]
    for i in range(10):
        for side, deploy, replica, method, status, ms in groups:
            service = "RecommendationService" if method == "ListRecommendations" else "ProductCatalogService"
            path = f"hipstershop.{service}/{method}" if method != "_OTHER" else method
            labels = (
                f'k8s_namespace_name="boutique",k8s_deployment_name="{deploy}",k8s_pod_name="{deploy}-abcde-{replica}",'
                f'rpc_system_name="grpc",rpc_method="{path}",rpc_response_status_code="{status}",instance="private-collector"'
            )
            metric = f"rpc_{side}_call_duration_seconds"
            when = at - 136 + i * 15
            yield f"{metric}_count{{{labels}}} {i} {when}"
            for le, bound in (("0.1", 100), ("0.25", 250), ("0.5", 500), ("+Inf", float("inf"))):
                yield f'{metric}_bucket{{{labels},le="{le}"}} {i if ms <= bound else 0} {when}'
    yield "# EOF"


def run(promtool, prometheus, root):
    at = (int(time.time()) // 7200 - 1) * 7200 + 1200
    data = root / "samples.om"
    data.write_text("\n".join(fixture(at)) + "\n", encoding="ascii", newline="\n")
    config = root / "prometheus.yml"
    config.write_text("global:\n  scrape_interval: 15s\nscrape_configs: []\n", encoding="ascii")
    storage = root / "db"
    subprocess.run(
        [promtool, "tsdb", "create-blocks-from", "openmetrics", data, storage],
        cwd=root,
        stdout=subprocess.DEVNULL,
        timeout=30,
        check=True,
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        address = "127.0.0.1:" + str(sock.getsockname()[1])
    opener = build_opener(ProxyHandler({}))
    url = "http://" + address
    proc = subprocess.Popen(
        [
            prometheus,
            "--config.file=" + str(config),
            "--storage.tsdb.path=" + str(storage),
            "--web.listen-address=" + address,
            "--log.level=error",
        ],
        cwd=root,
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while True:
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("local Prometheus not ready")
            try:
                with opener.open(url + "/-/ready", timeout=1) as reply:
                    if reply.status == 200:
                        break
            except (URLError, TimeoutError):
                time.sleep(0.1)
        query = subprocess.check_output([*_COMMAND, "--query"], timeout=10).decode().strip()
        endpoint = url + "/api/v1/query?" + urlencode({"query": query, "time": at})
        with opener.open(endpoint, timeout=10) as reply:
            payload = reply.read()
        output = subprocess.check_output(
            [*_COMMAND, "--at", str(at), "--stdin", "--json"], input=payload, timeout=10
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    result = json.loads(output)
    expected = sorted(
        [
            ("client", "frontend", "GetProduct", "ok", 0, 7),
            ("client", "frontend", "GetProduct", "ok", 0, 7),
            ("client", "frontend", "unresolved", "ok", 0, 0),
            ("client", "checkoutservice", "GetProduct", "ok", 7, 7),
            ("client", "recommendationservice", "ListProducts", "ok", 0, 7),
            ("client", "recommendationservice", "ListProducts", "non_ok", 0, 0),
            ("server", "productcatalogservice", "GetProduct", "ok", 0, 0),
            ("server", "recommendationservice", "ListRecommendations", "ok", 7, 7),
        ]
    )
    found = sorted(
        (
            s["side"],
            s["deployment"],
            s["method"],
            s["status"],
            s["at_least_180ms_min"],
            s["at_least_180ms_max"],
        )
        for s in result["rows"]
    )
    if (
        found != expected
        or result["series"] != 32
        or b"private" in output
        or any(
            (s["calls"], s["samples"], s["start_age_ms"], s["end_age_ms"]) != (7, 8, 106000, 1000)
            for s in result["rows"]
        )
    ):
        raise ValueError("unexpected result for the local RPC counters")
    return {"series": 32, "groups": len(found), "observed_increments": 7, "same_bucket_ms": [110, 220]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--promtool", type=Path, required=True)
    cli.add_argument("--prometheus", type=Path, required=True)
    args = cli.parse_args()
    with TemporaryDirectory(prefix="obi-loopback-") as tmp:
        print(json.dumps(run(args.promtool.resolve(), args.prometheus.resolve(), Path(tmp))))


if __name__ == "__main__":
    main()
