"""Verify OTLP export feedback in two pinned applications using isolated test processes."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream
from .catalog_path import _read_result

_TARGETS = (upstream.FRONTEND, upstream.CHECKOUT)
_BOOT = {
    upstream.FRONTEND: """otel.SetTextMapPropagator(prop)
    svc:=new(frontendServer)
    if _,err:=initTracing(nil,ctx,svc);err!=nil {t.Fatal("cannot initialize frontend")}
    defer svc.collectorConn.Close()
    mustConnGRPC(ctx,&business,addr)""",
    upstream.CHECKOUT: """initTracing()
    mustConnGRPC(ctx,&business,addr)
    otel.SetTextMapPropagator(prop)""",
}
_TEST = "TestExportFeedback"


def _one(source: Path, module: Path, *, separate: bool, timer: bool):
    allowed = (
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "TEMP",
        "TMP",
        "TMPDIR",
        "GOPATH",
        "GOMODCACHE",
        "GOCACHE",
        "GOROOT",
    )
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(
        GOPROXY="off",
        GOSUMDB="off",
        GOWORK="off",
        GOENV="off",
        GOTOOLCHAIN="local",
        GOTELEMETRY="off",
        CGO_ENABLED="0",
        OTEL_SERVICE_NAME=module.name,
        OTEL_BSP_SCHEDULE_DELAY="80" if timer else "60000",
        OTEL_BSP_MAX_EXPORT_BATCH_SIZE="512",
    )
    with TemporaryDirectory(prefix="otel-export-check-") as tmp:
        root = Path(tmp)
        for key in upstream.LOCK:
            if key.startswith(module.as_posix() + "/"):
                upstream._copy(key, root, source)
        folder = root / module
        if module == upstream.FRONTEND:
            upstream._replace(
                folder / "deployment_details.go",
                "go loadDeploymentDetails()",
                "deploymentDetailsMap = map[string]string{}",
            )
        if separate:
            upstream.separate_collector(folder)
        path = folder / "export_feedback_test.go"
        shutil.copyfile(upstream.HERE / "overlay" / path.name, path)
        upstream._replace(path, "// BOOTSTRAP", _BOOT[module])
        proc = subprocess.run(
            [
                "go",
                "test",
                "-json",
                "-mod=readonly",
                "-buildvcs=false",
                "-count=1",
                "-timeout=15s",
                f"-run=^{_TEST}$",
                ".",
            ],
            cwd=folder,
            env=env,
            stdout=subprocess.PIPE,
            timeout=180,
            check=False,
        )
        return _read_result(proc, _TEST, "EXPORT_FEEDBACK ")


def verify(row, *, separate: bool, timer: bool):
    """Check the controlled exchange without assuming a precise timer delivery count."""
    fields = {
        "business_delivered",
        "export_spans_delivered",
        "export_spans_seen",
        "verified_headers",
        "shutdown_extra",
    }
    if type(row) is not dict or row.keys() != fields | {"samples"}:
        raise ValueError("unexpected feedback report")
    samples = row["samples"]
    if (
        type(samples) is not list
        or len(samples) != (1 if timer else 4)
        or not all(type(n) is int and 0 <= n <= 16 for n in [*samples, *(row[k] for k in fields)])
    ):
        raise ValueError("unexpected feedback counts")
    extra = row["shutdown_extra"]
    delivered = row["export_spans_delivered"]
    seen = row["export_spans_seen"]
    if (
        row["business_delivered"] != 1
        or extra > 1
        or samples[-1] + extra != delivered + 1
        or seen not in (delivered, delivered + 1)
        or row["verified_headers"] != seen
    ):
        raise ValueError("unverified OTLP exchange")
    if separate:
        if seen or delivered or any(n != 1 for n in samples):
            raise ValueError("dedicated connection lost the business call or created a new span")
    elif (not timer and samples != [1, 2, 3, 4]) or (timer and samples[0] < 3):
        raise ValueError("insufficient consecutive export evidence")


def run(source, *, timer=False):
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    results = {}
    for module in _TARGETS:
        results[module.name] = {
            name: _one(source, module, separate=separate, timer=timer)
            for name, separate in (("original", False), ("dedicated", True))
        }
        for name, report in results[module.name].items():
            verify(report, separate=name == "dedicated", timer=timer)
    return {"revision": upstream.REVISION, "mode": "480ms" if timer else "four_flushes", "services": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--timer", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.source, timer=args.timer), separators=(",", ":")))


if __name__ == "__main__":
    main()
