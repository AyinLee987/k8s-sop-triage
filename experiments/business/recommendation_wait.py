"""Compare three delays after a synthetic list marker on the pinned product page.

Requires Go 1.25+ (testing/synctest) and an already populated offline module cache.
All durations use the same virtual clock inside the in-memory Go test.
"""

import argparse
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from . import upstream
from .catalog_path import _read_result

_TEST = "TestRecommendationWait"
_OVERLAYS = ("product_route_test.go", "recommendation_wait_test.go")
_NUMBERS = (
    "http_status",
    "displayed",
    "request_ms",
    "marker_to_complete_ms",
    "marker_to_list_reply_ms",
    "list_reply_to_last_detail_ms",
    "last_detail_to_complete_ms",
)


def _measurement(row) -> bool:
    if type(row) is not dict or row.keys() != {"case", "detail_rpc_ms", *_NUMBERS}:
        return False
    calls = row["detail_rpc_ms"]
    return (
        type(row["case"]) is str
        and type(calls) is list
        and len(calls) == 5
        and all(
            type(n) is int and 0 <= n < 2**63
            for n in (*calls, *(row[k] for k in _NUMBERS))
        )
    )


def _check(rows: list[dict]) -> None:
    """Check the observational ambiguity across trials, independent of the injection plan."""
    if type(rows) is not list or len(rows) != 4 or not all(map(_measurement, rows)):
        raise ValueError("invalid recommendation measurements")
    cases = {r["case"]: r for r in rows}
    if set(cases) != {
        "control",
        "list_reply",
        "five_details",
        "first_write",
    }:
        raise ValueError("missing or duplicate wait trial")
    if {(r["http_status"], r["displayed"]) for r in rows} != {(200, 4)}:
        raise ValueError("product page outcomes differ")
    total = cases["list_reply"]["marker_to_complete_ms"]
    if total <= 0:
        raise ValueError("unequal or missing wait")
    # Project the two intermediate client timestamps onto the same marker-relative
    # clock. With either timestamp alone two of the three delayed runs coincide.
    boundaries = {}
    for name, r in cases.items():
        end = 0 if name == "control" else total
        if r["marker_to_complete_ms"] != end or r["request_ms"] != end:
            raise ValueError("unequal or missing wait")
        reply = r["marker_to_list_reply_ms"]
        last = reply + r["list_reply_to_last_detail_ms"]
        calls = r["detail_rpc_ms"]
        if (
            not 0 <= reply <= last <= end
            or last + r["last_detail_to_complete_ms"] != end
            or len(set(calls)) != 1
            or sum(calls) != last - reply
        ):
            raise ValueError("inconsistent stage durations")
        if name != "control":
            boundaries[name] = (reply, last)
    if boundaries != {
        "list_reply": (total, total),
        "five_details": (0, total),
        "first_write": (0, 0),
    }:
        raise ValueError(
            "expected only the joint boundaries to distinguish all delayed trials"
        )


def _run_overlay(
    source: Path,
    name: str,
    overlays: tuple[str, ...],
    prefix: str,
    *,
    collector: bool = False,
    capture_pages: bool = False,
) -> list[dict] | dict:
    source = source.resolve()
    if source.name == "src":
        source = source.parent
    with TemporaryDirectory(prefix="boutique-recommendation-wait-") as tmp:
        root = Path(tmp).resolve()
        frontend = root / upstream.FRONTEND
        for entry in upstream.LOCK:
            if entry.startswith("src/frontend/"):
                upstream._copy(entry, root, source)
        # Suppress just the startup cloud metadata lookup in this disposable copy.
        upstream._replace(
            frontend / "deployment_details.go",
            "go loadDeploymentDetails()",
            "deploymentDetailsMap = map[string]string{}",
        )
        if collector:
            upstream.separate_collector(frontend)
        # Share the product-route synthetic dependencies without running its tests.
        overlay = Path(__file__).resolve().with_name("overlay")
        files = {str(frontend / file): str(overlay / file) for file in overlays}
        mapping = root / "overlay.json"
        mapping.write_text(json.dumps({"Replace": files}), encoding="utf-8")
        allowed = [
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
        ]
        env = {k: os.environ[k] for k in allowed if k in os.environ}
        env.update(
            GOPROXY="off",
            GOSUMDB="off",
            GOWORK="off",
            GOENV="off",
            GOTOOLCHAIN="local",
            GOTELEMETRY="off",
            CGO_ENABLED="0",
        )
        proc = subprocess.run(
            [
                "go",
                "test",
                "-json",
                "-mod=readonly",
                "-buildvcs=false",
                f"-overlay={mapping}",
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
        result = _read_result(proc, name, prefix)
        if capture_pages:
            local = frontend / "product_pages.local.json"
            if not isinstance(result, dict) or not collector or local.stat().st_size > 1 << 20:
                raise ValueError("unexpected local page capture")
            result["browser"] = json.loads(local.read_bytes())
        return result


def run(source: Path) -> dict:
    rows = _run_overlay(source, _TEST, _OVERLAYS, "RECOMMENDATION_WAIT ")
    _check(rows)
    return {"revision": upstream.REVISION, "clock": "testing/synctest", "cases": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--source",
        required=True,
        type=Path,
        help="pinned repository root or its src directory",
    )
    args = parser.parse_args()
    print(json.dumps(run(args.source), separators=(",", ":")))


if __name__ == "__main__":
    main()
