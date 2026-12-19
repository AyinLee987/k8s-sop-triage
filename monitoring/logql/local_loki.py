"""A disposable, loopback-only Loki. No credentials, external store, alert routing or analytics."""

from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode

import yaml

VERSION = "3.6.20"
LOOPBACK = "127.0.0.1"


def configure(base, web, grpc):
    return {
        "auth_enabled": False,
        "analytics": {"reporting_enabled": False},
        "server": {
            "http_listen_address": LOOPBACK,
            "grpc_listen_address": LOOPBACK,
            "http_listen_port": web,
            "grpc_listen_port": grpc,
            "log_level": "warn",
        },
        "memberlist": {"bind_addr": [LOOPBACK], "bind_port": 0},
        "common": {
            "instance_addr": LOOPBACK,
            "path_prefix": base,
            "replication_factor": 1,
            "ring": {"kvstore": {"store": "inmemory"}},
            "storage": {
                "filesystem": {"chunks_directory": f"{base}/chunks", "rules_directory": f"{base}/rules"}
            },
        },
        "ingester": {"max_chunk_age": "24h", "lifecycler": {"min_ready_duration": "0s", "final_sleep": "0s"}},
        # Every isolated fixture window must include freshly pushed, unflushed samples.
        "querier": {"query_ingesters_within": "0s"},
        "schema_config": {
            "configs": [
                {
                    "from": "2024-01-01",
                    "store": "tsdb",
                    "object_store": "filesystem",
                    "schema": "v13",
                    "index": {"prefix": "index_", "period": "24h"},
                }
            ]
        },
    }


class QueryError(Exception):
    pass


class Local:
    def __init__(self, port, process):
        self.port = port
        self.process = process

    def http(self, path, payload=None):
        if self.process.poll() is not None:
            raise RuntimeError("temporary Loki exited")
        conn = http.client.HTTPConnection(LOOPBACK, self.port, timeout=18)
        try:
            conn.request(
                "GET" if payload is None else "POST",
                path,
                body=json.dumps(payload) if payload is not None else None,
                headers={"Content-Type": "application/json"},
            )
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def push(self, values):
        stream = {
            "namespace": "boutique",
            "app": "frontend",
            "container": "server",
            "pod": "synthetic-frontend",
        }
        status, data = self.http("/loki/api/v1/push", {"streams": [{"stream": stream, "values": values}]})
        if status != 204:
            raise RuntimeError(f"synthetic push failed ({status}) {data[:200]!r}")

    def query(self, expression, stamp):
        return [float(value["value"][1]) for value in self.vector(expression, stamp)]

    def vector(self, expression, stamp):
        """Return samples with their labels for multi-stream controls."""
        if type(stamp) is not int or stamp % 1_000_000:
            raise ValueError("expected a millisecond-aligned instant in nanoseconds")
        params = urlencode({"query": expression, "time": str(stamp)})
        status, body = self.http("/loki/api/v1/query?" + params)
        if status != 200:
            raise QueryError(f"{status} {body[:500].decode(errors='replace')}")
        # A float conversion here could erase even a real discrepancy.
        reply = json.loads(body, parse_float=Decimal)
        if reply.get("status") != "success" or reply.get("warnings"):
            raise QueryError("incomplete instant metric response")
        data = reply["data"]
        if data["resultType"] != "vector":
            raise ValueError("expected an instant metric vector")
        # Instant result clocks are expressed in seconds. Empty vectors
        # contain no time evidence. Never infer ingestion time from this check.
        expected = Decimal(stamp).scaleb(-9)
        if not isinstance(data["result"], list):
            raise QueryError("invalid instant metric samples")
        for sample in data["result"]:
            pair = sample.get("value") if isinstance(sample, dict) else None
            if not isinstance(pair, list) or len(pair) != 2:
                raise QueryError("invalid instant metric sample")
            if type(pair[0]) not in (int, Decimal) or pair[0] != expected:
                raise QueryError("unexpected evaluation instant")
        return data["result"]


@contextmanager
def local_loki(executable: Path):
    with TemporaryDirectory(prefix="synthetic-logql-") as d:
        root = Path(d).resolve()
        # Guard against reusing the same ephemeral port for the two listeners.
        with socket.socket() as web, socket.socket() as grpc:
            web.bind((LOOPBACK, 0))
            grpc.bind((LOOPBACK, 0))
            port = web.getsockname()[1]
            config = configure(root.as_posix(), port, grpc.getsockname()[1])
            (root / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        allowed = ("TEMP", "TMP", "TMPDIR", "WINDIR", "SYSTEMROOT", "PATH", "LANG")
        env = {key: os.environ[key] for key in allowed if key in os.environ}
        log = root / "server.log"
        with log.open("xb") as stream:
            p = subprocess.Popen(
                [executable.resolve(), "-config.file=config.yaml"],
                env=env,
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
            )
            try:
                local = Local(port, p)
                until = time.monotonic() + 35
                while time.monotonic() < until and p.poll() is None:
                    try:
                        if local.http("/ready")[0] == 200:
                            status, data = local.http("/loki/api/v1/status/buildinfo")
                            if status != 200 or json.loads(data)["version"] != VERSION:
                                raise RuntimeError(f"expected Loki {VERSION}")
                            status, config = local.http("/config")
                            if (
                                status != 200
                                or yaml.safe_load(config)["limits_config"]["max_query_series"] != 500
                            ):
                                raise RuntimeError("expected Loki's default max_query_series=500")
                            break
                    except (OSError, http.client.HTTPException):
                        pass
                    time.sleep(0.2)
                else:
                    raise RuntimeError(
                        f"Loki startup failed: {log.read_text(encoding='utf8', errors='replace')[-1000:]}"
                    )
                yield local
            finally:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait(timeout=5)
