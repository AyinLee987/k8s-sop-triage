"""Round 139. Render the one-shot product client and read its private JSONL format."""

from __future__ import annotations

import inspect
import json
import re
from datetime import datetime
from statistics import median

from experiments.business.incident_copy import labels

NAME = "slow-probe"
IMAGE = (
    "us-central1-docker.pkg.dev/google-samples/microservices-demo/loadgenerator:v0.10.3"
)
COUNT = 24
PERIOD_NS = 3_730_000_000
LATE_NS = 100_000_000
SLOW_NS = 180_000_000


def _worker(count, period_ns):
    """Standalone standard-library program copied into the Pod command."""
    import http.client
    import json
    import threading
    import time

    def utc():
        seconds, nanos = divmod(time.time_ns(), 1_000_000_000)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds))
        return f"{stamp}.{nanos // 1000:06d}Z"

    output = threading.Lock()

    def fetch(seq, due):
        # One connection per GET. No proxies, redirect handling, cookies or retries.
        conn = http.client.HTTPConnection("frontend", 80, timeout=10)
        status = error = None
        start_utc = utc()
        start = time.monotonic_ns()
        try:
            conn.request("GET", "/product/OLJCESPC7Z")
            response = conn.getresponse()
            status = response.status
            response.read()  # Include the complete body and detect a truncated Content-Length.
        except TimeoutError:
            error = "timeout"
        except (OSError, http.client.HTTPException, ValueError):
            # An exception may contain a response, a header or an identifier.
            error = "request"
        elapsed = time.monotonic_ns() - start
        end_utc = utc()
        conn.close()
        row = {
            "seq": seq,
            "start_utc": start_utc,
            "end_utc": end_utc,
            "late_ns": start - due,
            "elapsed_ns": elapsed,
            "status": status,
            "error": error,
        }
        with output:
            print(json.dumps(row, separators=(",", ":")), flush=True)

    # Do not let one slow response change subsequent scheduled start times.
    workers = []
    origin = time.monotonic_ns()
    for i in range(count):
        due = origin + i * period_ns
        while (remaining := due - time.monotonic_ns()) > 0:
            time.sleep(remaining / 1_000_000_000)
        worker = threading.Thread(target=fetch, args=(i + 1, due))
        worker.start()
        workers.append(worker)
    for worker in workers:
        worker.join()


def pod(ns: str, stage: int, image: str) -> dict:
    if type(stage) is not int or not 1 <= stage <= 8 or image != IMAGE:
        raise ValueError("expected a stage in 1..8 and the cached loadgenerator image")
    tags = {**labels(ns), "app": NAME}
    script = inspect.getsource(_worker) + f"\n_worker({COUNT}, {PERIOD_NS})\n"
    container = {
        "name": NAME,
        "image": image,
        "imagePullPolicy": "Never",
        "command": ["python3", "-I", "-B", "-u", "-c", script],
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "privileged": False,
            "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]},
        },
        "resources": {
            "requests": {"cpu": "200m", "memory": "128Mi"},
            "limits": {"cpu": "200m", "memory": "128Mi"},
        },
    }
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": f"{NAME}-{stage}", "namespace": ns, "labels": tags},
        "spec": {
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "restartPolicy": "Never",
            "activeDeadlineSeconds": 150,
            "terminationGracePeriodSeconds": 3,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 1000,
                "runAsGroup": 1000,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [container],
        },
    }


def _utc(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z", value
    ):
        return False
    try:
        datetime.fromisoformat(value[:-1])
    except ValueError:
        return False
    return True


def _row(line):
    # kubectl logs may prefix a container timestamp. Never use it for latency.
    line = re.sub(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\s+", "", line)
    try:
        row = json.loads(line)
    except ValueError:
        raise ValueError("invalid probe log") from None
    fields = {"seq", "start_utc", "end_utc", "late_ns", "elapsed_ns", "status", "error"}
    if not isinstance(row, dict) or row.keys() != fields:
        raise ValueError("invalid probe fields")
    status = row["status"]
    if not (
        type(row["seq"]) is int
        and 1 <= row["seq"] <= COUNT
        and _utc(row["start_utc"])
        and _utc(row["end_utc"])
        and row["start_utc"] <= row["end_utc"]
        and all(
            type(row[k]) is int and 0 <= row[k] <= 150_000_000_000
            for k in ("elapsed_ns", "late_ns")
        )
        and row["error"] in (None, "timeout", "request")
        and (
            (status is None and row["error"] is not None)
            or (type(status) is int and 100 <= status <= 599)
        )
    ):
        raise ValueError("invalid probe reading")
    return row


def parse(text: str) -> dict:
    """Summarize complete HTTP 200s. The caller must also verify the lab conditions."""
    rows = [_row(line.strip()) for line in text.splitlines() if line.strip()]
    rows.sort(key=lambda r: r["seq"])
    if len({r["seq"] for r in rows}) != len(rows):
        raise ValueError("duplicate probe sequence")
    good = [r["elapsed_ns"] for r in rows if r["status"] == 200 and r["error"] is None]
    late = sum(r["late_ns"] > LATE_NS for r in rows)
    summary = {
        "start_utc": min((r["start_utc"] for r in rows), default=None),
        "end_utc": max((r["end_utc"] for r in rows), default=None),
        "attempts": len(rows),
        "missed": COUNT - len(rows),
        "failed": len(rows) - len(good),
        "late": late,
        "max_late_ms": max(r["late_ns"] for r in rows) / 1e6 if rows else None,
        "median_ms": median(good) / 1e6 if good else None,
        "slow": sum(ns >= SLOW_NS for ns in good),
        "valid": len(good) == COUNT and late == 0,
    }
    for row in rows:
        row["elapsed_ms"] = row.pop("elapsed_ns") / 1e6
        row["late_ms"] = row.pop("late_ns") / 1e6
    return {**summary, "rows": rows}
