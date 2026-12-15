"""Check v0.10.3 frontend recommendation fan-out using only in-memory gRPC services."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream


def _read_result(proc, name, prefix):
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    # go test -json can break a single stdout line into multiple output events.
    output = "".join(
        ev.get("Output", "") for ev in events if ev.get("Test") == name and ev["Action"] == "output"
    )
    rows = [line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)]
    passed = any(ev.get("Test") == name and ev["Action"] == "pass" for ev in events)
    if proc.returncode or not passed or len(rows) != 1:
        tail = "".join(ev.get("Output", "") for ev in events)[-2000:]
        raise RuntimeError(f"{name} failed or absent\n{tail}")
    return json.loads(rows[0])


def run(source: Path, *, product_route: bool = False) -> dict:
    """Copy only locked frontend files. No upstream download or module resolution over the network."""
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    with TemporaryDirectory(prefix="boutique-catalog-") as tmp:
        root = Path(tmp).resolve()
        frontend = root / upstream.FRONTEND
        for name in upstream.LOCK:
            if name.startswith("src/frontend/"):
                upstream._copy(name, root, source)
        # The production init starts a cloud metadata lookup even under go test.
        # Disable only that startup task in the temporary copy. Leave rpc.go untouched.
        upstream._replace(
            frontend / "deployment_details.go",
            "go loadDeploymentDetails()",
            "deploymentDetailsMap = map[string]string{}",
        )
        name = "TestProductRoute" if product_route else "TestCatalogPath"
        filename = "product_route_test.go" if product_route else "catalog_path_test.go"
        test = Path(__file__).resolve().with_name("overlay") / filename
        overlay = root / "overlay.json"
        overlay.write_text(json.dumps({"Replace": {str(frontend / test.name): str(test)}}), encoding="utf-8")
        allowed = {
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
            "CGO_ENABLED",
        }
        env = {k: os.environ[k] for k in allowed if k in os.environ}
        env.update(
            GOPROXY="off", GOSUMDB="off", GOWORK="off", GOENV="off", GOTOOLCHAIN="local", GOTELEMETRY="off"
        )
        proc = subprocess.run(
            [
                "go",
                "test",
                "-json",
                "-mod=readonly",
                "-buildvcs=false",
                f"-overlay={overlay}",
                "-count=1",
                "-timeout=45s",
                f"-run=^{name}$",
                ".",
            ],
            check=False,
            cwd=frontend,
            env=env,
            stdout=subprocess.PIPE,
            timeout=300,
        )
    prefix = "PRODUCT_ROUTE " if product_route else "CATALOG_PATH "
    return {"revision": upstream.REVISION, "cases": _read_result(proc, name, prefix)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", required=True, type=Path, help="pinned repository root or its src directory"
    )
    parser.add_argument("--product-route", action="store_true", help="exercise product page and templates")
    args = parser.parse_args()
    print(json.dumps(run(args.source, product_route=args.product_route), separators=(",", ":")))


if __name__ == "__main__":
    main()
