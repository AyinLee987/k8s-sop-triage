"""Check the pinned cart store's cache dependencies offline, without starting any service."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from triage.holmes_io import parse_object

from . import upstream

CALLS = {
    "add_miss": (1, 1),
    "get": (1, 0),
    "add_hit": (1, 1),
    "get_merged": (1, 0),
    "read_failure": (1, 0),
    "write_failure": (1, 1),
    "get_after_failures": (1, 0),
    "empty": (0, 1),
    "get_empty": (1, 0),
}
CHECKS = {"read_before_write", "wait_for_write", "quantity_merged", "failures_propagated", "empty_value_read"}


def _validated(payload: bytes) -> dict:
    """Only emit complete, typed evidence. Do not forward toolchain logs."""
    data = parse_object(payload)
    checks, calls = data.get("checks"), data.get("calls")
    if (
        set(data) != {"checks", "calls"}
        or not isinstance(checks, dict)
        or set(checks) != CHECKS
        or any(v is not True for v in checks.values())
        or not isinstance(calls, dict)
        or calls.keys() != CALLS.keys()
    ):
        raise ValueError("incomplete cache checks")
    for name, expected in CALLS.items():
        item = calls[name]
        if (
            not isinstance(item, dict)
            or set(item) != {"reads", "writes"}
            or any(type(v) is not int for v in item.values())
            or (item["reads"], item["writes"]) != expected
        ):
            raise ValueError("unexpected cache calls")
    return data


def run_checks(root: Path) -> bytes:
    """Build and run a purpose-built local Program.cs from the temporary tree."""
    cart = root / upstream.CART
    config = root / "NuGet.Config"
    config.write_text(
        "<configuration><packageSources><clear /></packageSources></configuration>", encoding="ascii"
    )
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "LOCALAPPDATA",
        "APPDATA",
        "ProgramData",
        "ProgramFiles",
        "ProgramFiles(x86)",
        "ProgramW6432",
        "DOTNET_ROOT",
        "DOTNET_CLI_HOME",
        "NUGET_PACKAGES",
    }
    env = {k: os.environ[k] for k in allowed if k in os.environ}
    env.update(
        DOTNET_CLI_TELEMETRY_OPTOUT="1",
        DOTNET_GENERATE_ASPNET_CERTIFICATE="false",
        DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true",
        DOTNET_NOLOGO="1",
        RestoreConfigFile=str(config),
        NuGetAudit="false",
    )
    binary = root / "out" / "cartservice.dll"
    for command, timeout in (
        (["dotnet", "build", "--disable-build-servers", "-o", binary.parent], 300),
        (["dotnet", binary], 30),
    ):
        proc = subprocess.run(
            command,
            check=False,
            cwd=cart,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
        if proc.returncode:
            raise RuntimeError("offline build or cache ordering check failed")
    return proc.stdout


def _run(root: Path) -> dict:
    shutil.copyfile(upstream.HERE / "overlay" / "CartOrdering.cs", root / upstream.CART / "Program.cs")
    return _validated(run_checks(root))


def verify(source: Path) -> dict:
    source = Path(source).resolve(strict=True)
    with TemporaryDirectory(prefix="boutique-cart-ordering-") as folder:
        root = Path(folder).resolve() / "lab"
        upstream.copy_sources(root, source)
        return _run(root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="local v0.10.3 root containing src")
    args = parser.parse_args(argv)
    try:
        result = verify(args.source)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        parser.error("check local sources, .NET 9, cached NuGet packages and cart ordering assertions")
    print(json.dumps(result, separators=(",", ":")))


if __name__ == "__main__":
    main()
