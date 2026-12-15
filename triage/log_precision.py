"""Opt-in timestamp conversion for the pinned kubernetes/logs Python implementation."""

from __future__ import annotations

import hashlib
import importlib.util
import re
from decimal import Decimal
from pathlib import Path

SHA = "27c623ee3ab074734cf0d72964bafd11245b5f80"
HASHES = {
    "utils.py": "e66dda068295b56e70a64d996585b302e1622fa44f17875ec80a17de65a58bf1",
    "logging_utils/logging_api.py": "219e9e1d759fc6c1693a0cbb1c16b4e17e370cfd7193dc3a304d8e3ac5c2b057",
    "kubernetes_logs.py": "3140f03b611249a1df7b498676f9b958635b61833265eef24894bfe8a9785e12",
}


def verified(source):
    root = source.resolve()
    files = {}
    for name, expected in HASHES.items():
        path = root / "holmes/plugins/toolsets" / name
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 100_000:
            raise ValueError("missing or unsafe pinned source")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("source digest mismatch")
        files[name] = raw
    return files


ABSOLUTE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,9})?(?:Z|[+-][0-9]{2}:[0-9]{2})"
)
MODE = "fixed-ms-v1"


def installed_root():
    spec = importlib.util.find_spec("holmes")
    if not spec or not spec.origin:
        raise ValueError("the pinned Holmes Python package is not installed")
    root = Path(spec.origin).resolve().parents[1]
    verified(root)
    return root


def adapt(original, to_unix_ms):
    """Change only two explicit, timezone-qualified absolute bounds. Don't adjust the application clock."""

    def bounds(start, end, default_time_span_seconds):
        # Let the upstream parser handle errors, relative offsets, open-ended spans and defaults.
        old = original(start, end, default_time_span_seconds)
        if not all(isinstance(v, str) and ABSOLUTE.fullmatch(v) for v in (start, end)):
            return old
        if "." not in start and "." not in end:
            return old
        earlier, later = sorted(to_unix_ms(v) for v in (start, end))
        if earlier <= 0:
            return old
        # filter_logs multiplies by 1000 before assigning to TimeFilter's two int fields.
        # Binary floating point can produce a non-integral value. Keep its inclusive end.
        return Decimal(earlier).scaleb(-3), Decimal(later).scaleb(-3)

    return bounds


def install(namespace):
    """Isolate the change to one module in a dedicated child process."""
    if namespace["filter_logs"].__globals__ is not namespace:
        raise ValueError("unexpected log tool binding")
    namespace["process_timestamps_to_int"] = adapt(
        namespace["process_timestamps_to_int"], namespace["to_unix_ms"]
    )


def check_loaded(logs):
    """Require the real loaded filter to pass an in-memory canary before starting the CLI."""
    params = logs.FetchPodLogsParams(
        namespace="synthetic",
        pod_name="synthetic",
        start_time="2025-01-01T00:00:00.500Z",
        end_time="2025-01-01T00:00:00.830Z",
    )
    base = 1735689600000
    lines = [logs.StructuredLog(timestamp_ms=base + n, container="test", content="x") for n in (0, 581, 900)]
    rows, count, *_ = logs.filter_logs(lines, params)
    if count != 1 or [row.timestamp_ms for row in rows] != [base + 581]:
        raise ValueError("unexpected loaded Holmes log window behavior")
