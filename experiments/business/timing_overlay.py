"""Install the optional Charge stopwatch on a fresh, pinned, loopback-only copy."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream


def install(root: Path):
    checkout = root / upstream.CHECKOUT
    client = checkout / "main.go"
    server = checkout / "fixture/main.go"
    overlay = Path(__file__).with_name("overlay")
    if (
        'fmt.Sprintf("127.0.0.1:%s", port)' not in client.read_text(encoding="utf-8")
        or not server.is_file()
        or server.read_bytes() != (overlay / "fixture.go").read_bytes()
        or not (checkout / "guard.go").is_file()
    ):
        raise ValueError("timing requires upstream.prepare and upstream.local_only")

    # Pass the probe user locally. The Charge protobuf and its handling stay unchanged.
    upstream._replace(client, "cs.chargeCard(ctx, &total,", "cs.chargeCard(ctx, req.UserId, &total,")
    upstream._replace(client, "chargeCard(ctx context.Context,", "chargeCard(ctx context.Context, user string,")
    upstream._replace(
        client,
        "pb.NewPaymentServiceClient(cs.paymentSvcConn).Charge(ctx, &pb.ChargeRequest{",
        "cs.measuredCharge(ctx, user, &pb.ChargeRequest{",
    )
    upstream._replace(
        server,
        "func (f *fixtures) Charge(ctx context.Context, req *pb.ChargeRequest) (*pb.ChargeResponse, error) {",
        """func (f *fixtures) chargeCore(ctx context.Context, req *pb.ChargeRequest, waits int) (*pb.ChargeResponse, error) {
	for range waits {
		delayCharge()
	}""",
    )
    shutil.copyfile(overlay / "timing_client.go", checkout / "timing_client.go")
    shutil.copyfile(overlay / "timing_server.go", server.with_name("timing_server.go"))


def run_tests(root: Path):
    """Explicit offline check after install(). Requires a populated Go module cache."""
    checkout = (root / upstream.CHECKOUT).resolve()
    overlay = Path(__file__).resolve().with_name("overlay")
    targets = [(checkout, "timing_client"), (checkout / "fixture", "timing_server")]
    if any(not (folder / f"{name}.go").is_file() for folder, name in targets):
        raise ValueError("install the timing overlay before running tests")
    # Mount only the two tests for this invocation. Do not modify an installed sandbox.
    files = {str(folder / f"{name}_test.go"): str(overlay / f"{name}_test.go") for folder, name in targets}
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
    env.update(GOPROXY="off", GOSUMDB="off", GOWORK="off", GOENV="off", GOTOOLCHAIN="local", GOTELEMETRY="off")
    with TemporaryDirectory() as tmp:
        mapping = Path(tmp) / "overlay.json"
        mapping.write_text(json.dumps({"Replace": files}), encoding="utf-8")
        proc = subprocess.run(
            [
                "go",
                "test",
                "-json",
                "-mod=readonly",
                "-buildvcs=false",
                f"-overlay={mapping}",
                "-count=1",
                "-timeout=30s",
                "-run=^TestChargeTiming",
                ".",
                "./fixture",
            ],
            check=False,
            cwd=checkout,
            env=env,
            stdout=subprocess.PIPE,
            timeout=300,
        )
    # go test can exit successfully when a package has no tests. Require all
    # three controls and keep successful CLI output limited to the lab JSON.
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    passed = {ev.get("Test") for ev in events if ev.get("Action") == "pass"}
    expected = {"TestChargeTimingClient", "TestChargeTimingRejectBadTrailer", "TestChargeTimingServer"}
    if proc.returncode or not expected <= passed:
        log = "".join(ev.get("Output", "") for ev in events)
        raise RuntimeError(f"Go timing tests failed or absent {sorted(expected - passed)}\n{log[-2000:]}")
