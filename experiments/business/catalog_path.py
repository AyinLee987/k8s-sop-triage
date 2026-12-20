"""Check v0.10.3 frontend recommendation fan-out using only in-memory gRPC services."""

import argparse
import json
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.holmes_io import parse_json, parse_object, read_payload, read_response
from triage.log_time import timestamp_ns

from . import upstream


def _read_result(proc, name, prefix):
    events = [parse_json(line) for line in proc.stdout.splitlines()]
    # go test -json can break a single stdout line into multiple output events.
    output = "".join(
        ev.get("Output", "") for ev in events if ev.get("Test") == name and ev["Action"] == "output"
    )
    rows = [line[len(prefix) :] for line in output.splitlines() if line.startswith(prefix)]
    passed = any(ev.get("Test") == name and ev["Action"] == "pass" for ev in events)
    if proc.returncode or not passed or len(rows) != 1:
        tail = "".join(ev.get("Output", "") for ev in events)[-2000:]
        raise RuntimeError(f"{name} failed or absent\n{tail}")
    return parse_json(rows[0])


@contextmanager
def _run_fixture(source: Path, name: str, *, retry_probe: str | None = None):
    """Copy only locked frontend files. No upstream download or module resolution over the network."""
    if name == "TestCartRetryProbe":
        if type(retry_probe) is not str or retry_probe not in {
            f"{duration}.{case}"
            for duration in ("once", "three")
            for case in ("open", "committed", "disabled", "both")
        }:
            raise ValueError("invalid retry probe")
    elif retry_probe is not None:
        raise ValueError("unexpected retry probe")
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    with TemporaryDirectory(prefix="boutique-catalog-") as tmp:
        root = Path(tmp).resolve()
        frontend = root / upstream.FRONTEND
        for entry in upstream.LOCK:
            if entry.startswith("src/frontend/"):
                upstream._copy(entry, root, source)
        # The production init starts a cloud metadata lookup even under go test.
        # Disable only that startup task in the temporary copy. Leave rpc.go untouched.
        upstream._replace(
            frontend / "deployment_details.go",
            "go loadDeploymentDetails()",
            "deploymentDetailsMap = map[string]string{}",
        )
        fixture = "TestCartAttempts" if name in ("TestCartAttemptSignals", "TestCartRetryProbe") else name
        filename = {
            "TestCatalogPath": "catalog_path_test.go",
            "TestProductRoute": "product_route_test.go",
            "TestProductCapture": "product_route_test.go",
            "TestProductBoundary": "product_route_test.go",
            "TestProductRecovery": "product_route_test.go",
            "TestCartBoundary": "cart_boundary_test.go",
            "TestCartQuote": "cart_quote_test.go",
            "TestCartQuoteRoute": "cart_quote_test.go",
            "TestQuoteReturns": "quote_returns_test.go",
            "TestQuoteLinked": "quote_linked_test.go",
            "TestQuoteRecovery": "quote_linked_test.go",
            "TestQuoteBatch": "quote_batch_test.go",
            "TestQuoteRelay": "quote_relay_test.go",
            "TestCartConnectionRoute": "cart_connection_test.go",
            "TestCartSpan": "cart_span_test.go",
            "TestCartArrival": "cart_arrival_test.go",
            "TestCartAttempts": "cart_attempt_test.go",
            "TestCartLogFilter": "cart_filter_test.go",
            "TestCartChallenges": "cart_boundary_test.go",
        }[fixture]
        test = Path(__file__).resolve().with_name("overlay") / filename
        overlay = root / "overlay.json"
        files = [test]
        if fixture in (
            "TestQuoteReturns", "TestQuoteRelay", "TestQuoteLinked", "TestQuoteRecovery",
            "TestQuoteBatch", "TestCartAttempts",
        ):
            files.append(test.with_name("quote_stats_test.go"))
        if fixture == "TestCartAttempts":
            files.append(test.with_name("cart_arrival_test.go"))
        if fixture in ("TestCartArrival", "TestCartAttempts"):
            files.append(test.with_name("cart_span_test.go"))
        if fixture in (
            "TestCartConnectionRoute", "TestCartSpan", "TestCartArrival", "TestCartAttempts",
            "TestCartLogFilter", "TestQuoteReturns", "TestQuoteRelay",
        ):
            files.append(test.with_name("cart_quote_test.go"))
        if fixture == "TestQuoteRelay":
            files.append(test.with_name("quote_returns_test.go"))
        if fixture in ("TestQuoteLinked", "TestQuoteRecovery", "TestQuoteBatch"):
            files.extend(
                test.with_name(extra)
                for extra in ("cart_quote_test.go", "cart_filter_test.go", "quote_returns_test.go")
            )
        overlay.write_text(
            json.dumps({"Replace": {str(frontend / f.name): str(f) for f in files}}), encoding="utf-8"
        )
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
        if retry_probe is not None:
            env["CART_LAB_PROBE"] = retry_probe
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
        yield frontend, proc


@contextmanager
def product_capture(source: Path, *, neutral: bool = False):
    """Keep raw responses only during local validation of synthetic observations."""
    name = "TestProductBoundary" if neutral else "TestProductCapture"
    with _run_fixture(source, name) as (frontend, proc):
        count = _read_result(proc, name, "PRODUCT_CAPTURE ")
        directory = frontend / "product-capture"
        rows = json.loads((directory / "index.json").read_bytes())
        if count != len(rows):
            raise ValueError("incomplete product fixture")
        yield directory, rows


_PRODUCT_CASES = (
    "zero",
    "one",
    "five",
    "recommendation_error",
    "detail_3_error",
    "detail_5_error",
    "primary_error",
    "duplicate",
)


def _check_recovery_capture(directory: Path, count: int):
    phases = ("before", "after")
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("missing paired product fixture")
    if type(count) is not int or count != 2 * len(_PRODUCT_CASES):
        raise ValueError("incomplete paired product fixture")
    windows = read_response(directory / "windows.json")
    if set(windows) != set(phases):
        raise ValueError("unexpected product capture phases")
    previous = 0
    for phase in phases:
        window = windows[phase]
        if (
            not isinstance(window, dict)
            or set(window) != {"start_ns", "stop_ns"}
            or any(type(value) is not int for value in window.values())
            or not previous <= window["start_ns"] < window["stop_ns"] < 2**63
        ):
            raise ValueError("invalid product capture window")
        previous = window["stop_ns"]
        folder = directory / phase
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("missing product capture phase")
        rows = parse_json(read_payload(folder / "index.json"))
        if not isinstance(rows, list) or len(rows) != len(_PRODUCT_CASES):
            raise ValueError("incomplete product capture index")
        for case, row in zip(_PRODUCT_CASES, rows):
            if (
                not isinstance(row, dict)
                or row.get("case") != case
                or type(row.get("http_status")) is not int
                or row["http_status"] != (500 if case == "primary_error" else 200)
            ):
                raise ValueError("unexpected product capture case")
            page = folder / (case + ".html")
            logs = read_payload(folder / (case + ".jsonl"))
            if not logs or page.is_symlink() or not page.is_file() or not page.stat().st_size:
                raise ValueError("incomplete product capture")
            for line in logs.splitlines():
                stamp = timestamp_ns(parse_object(line).get("timestamp"))
                if stamp is None or not window["start_ns"] <= stamp < window["stop_ns"]:
                    raise ValueError("event outside product capture window")


@contextmanager
def product_recovery_capture(source: Path):
    """Expose both serial batches only for the lifetime of a single local validation."""
    name = "TestProductRecovery"
    with _run_fixture(source, name) as (frontend, proc):
        directory = frontend / "product-recovery"
        _check_recovery_capture(directory, _read_result(proc, name, "PRODUCT_RECOVERY "))
        yield directory


def run(source: Path, *, product_route: bool = False) -> dict:
    name = "TestProductRoute" if product_route else "TestCatalogPath"
    prefix = "PRODUCT_ROUTE " if product_route else "CATALOG_PATH "
    with _run_fixture(source, name) as (_, proc):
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
