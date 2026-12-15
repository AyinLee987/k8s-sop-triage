"""Check v0.10.3 frontend recommendation fan-out using only in-memory gRPC services."""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream


def run(source: Path) -> dict:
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
        test = Path(__file__).resolve().with_name("overlay") / "catalog_path_test.go"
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
                "-run=^TestCatalogPath$",
                ".",
            ],
            check=False,
            cwd=frontend,
            env=env,
            stdout=subprocess.PIPE,
            timeout=300,
        )
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    outputs = [ev.get("Output", "") for ev in events]
    prefix = "CATALOG_PATH "
    payloads = [line[len(prefix) :] for line in outputs if line.startswith(prefix)]
    passed = any(ev.get("Test") == "TestCatalogPath" and ev["Action"] == "pass" for ev in events)
    if proc.returncode or not passed or len(payloads) != 1:
        raise RuntimeError("catalog path check failed or absent\n" + "".join(outputs)[-2000:])
    return {"revision": upstream.REVISION, "cases": json.loads(payloads[0])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source", required=True, type=Path, help="pinned repository root or its src directory"
    )
    args = parser.parse_args()
    print(json.dumps(run(args.source), separators=(",", ":")))


if __name__ == "__main__":
    main()
