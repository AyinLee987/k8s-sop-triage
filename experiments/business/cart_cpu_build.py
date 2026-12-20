"""Build the pinned Linux/amd64 test binary with a local Go module cache only."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream


def build(source: Path, out: Path):
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    target = out.resolve()
    env = {
        k: os.environ[k]
        for k in (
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
        if k in os.environ
    }
    env.update(
        GOARCH="amd64",
        GOOS="linux",
        CGO_ENABLED="0",
        GOPROXY="off",
        GOSUMDB="off",
        GOWORK="off",
        GOENV="off",
        GOTOOLCHAIN="local",
        GOTELEMETRY="off",
    )
    with TemporaryDirectory(prefix="cpu-cart-build-") as name:
        root = Path(name)
        front = root / upstream.FRONTEND
        for entry in upstream.LOCK:
            if entry.startswith("src/frontend/"):
                upstream._copy(entry, root, source)
        upstream._replace(
            front / "deployment_details.go",
            "go loadDeploymentDetails()",
            "deploymentDetailsMap = map[string]string{}",
        )
        for test in ("cart_quote_test.go", "cart_cpu_linux_test.go"):
            shutil.copyfile(upstream.HERE / "overlay" / test, front / test)
        binary = root / "cart-test"
        subprocess.run(
            ["go", "test", "-c", "-mod=readonly", "-buildvcs=false", "-trimpath", "-o", str(binary), "."],
            cwd=front,
            env=env,
            check=True,
            timeout=300,
        )
        target.mkdir(exist_ok=False)
        shutil.copyfile(binary, target / "cart-test")
        shutil.copytree(front / "templates", target / "templates")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    build(args.source, args.out)
