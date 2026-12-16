"""Compare simulated delivery delay and a paused currency worker using pinned handlers.

Requires Node 26+ with network permissions disabled. No gRPC server is started.
"""

import argparse
import json
import os
import shutil
import subprocess
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .upstream import REVISION

SOURCE = Path("src/currencyservice/server.js")
DIGEST = "43a6830c99adcf890fa1343c11ba35f2cb129026ec834c626ceec7ea646e3875"


def run(source: Path, *, sweep: bool = False) -> dict:
    root = source.resolve()
    path = root / (SOURCE.relative_to("src") if root.name == "src" else SOURCE)
    data = path.read_bytes()
    if sha256(data).hexdigest() != DIGEST:
        raise ValueError("currency source mismatch, use original v0.10.3 LF bytes")
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node 26+ is required for the currency experiment")
    runner = Path(__file__).resolve().with_name("overlay") / "currency_pause.cjs"
    with TemporaryDirectory(prefix="boutique-currency-") as tmp:
        # Never execute the service as a module. The runner rechecks this copy
        # and extracts four functions, with a data-only replacement for require.
        copy = Path(tmp).resolve() / "server.js"
        copy.write_bytes(data)
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}
        proc = subprocess.run(
            [
                node,
                "--permission",
                f"--allow-fs-read={copy}",
                str(runner),
                DIGEST,
                *(["--sweep"] if sweep else []),
            ],
            cwd=copy.parent,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
            timeout=20,
        )
        if proc.returncode:
            raise RuntimeError(
                "currency experiment failed, check Node 26+ and the pinned handler assertions\n"
                + proc.stderr.decode("utf-8", errors="replace")[-1500:]
            )
        result = json.loads(proc.stdout)
    return {"revision": REVISION, "source_sha256": DIGEST, **result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="local source root or its src directory",
    )
    args = parser.parse_args()
    print(json.dumps(run(args.source), separators=(",", ":")))


if __name__ == "__main__":
    main()
