"""Observe three existing upstream spans per order in the single-probe lab.

IDs are scoped to one sink process and discarded with the temporary directory.
Never correlate unpaired spans by arrival order, proximity, or duration.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path

from triage.holmes_io import parse_object

from .runtime import EXE
from .upstream import CHECKOUT

ROLES = {
    ("frontend", "client", "PlaceOrder"): "place_client",
    ("checkoutservice", "server", "PlaceOrder"): "place_server",
    ("checkoutservice", "client", "Charge"): "charge_client",
}
FIELDS = {"service", "kind", "method", "trace_id", "span_id", "parent_span_id", "duration_ns", "status"}


def build_sink(root, test=False):
    module = root / CHECKOUT
    folder = module / "rpcsink"
    folder.mkdir()
    overlay = Path(__file__).with_name("overlay")
    shutil.copyfile(overlay / "rpc_sink.go", folder / "main.go")
    shutil.copyfile(overlay / "http_sink.go", folder / "http.go")
    opts = ["-mod=readonly", "-buildvcs=false"]
    if test:
        shutil.copyfile(overlay / "rpc_sink_test.go", folder / "main_test.go")
        shutil.copyfile(overlay / "http_sink_test.go", folder / "http_test.go")
        subprocess.run(
            ["go", "test", *opts, "-count=1", "-timeout=40s", "./rpcsink"], cwd=module, timeout=300, check=True
        )
    subprocess.run(
        ["go", "build", *opts, "-o", root / ("rpcsink" + EXE), "./rpcsink"], cwd=module, timeout=300, check=True
    )


def _token(value):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) and value != "0" * 64


def _role(row):
    if set(row) != FIELDS or not all(type(row[key]) is str for key in FIELDS - {"duration_ns"}):
        raise ValueError("invalid or conflicting span")
    key = row["service"], row["kind"], row["method"]
    ns = row["duration_ns"]
    if (
        key not in ROLES
        or type(ns) is not int
        or not 0 <= ns <= 3600_000_000_000
        or row["status"] not in ("ok", "unset")
        or not _token(row["trace_id"])
        or not _token(row["span_id"])
        or (row["parent_span_id"] and not _token(row["parent_span_id"]))
    ):
        raise ValueError("unexpected RPC measurement")
    return ROLES[key]


def link(rows):
    """Exactly one directed path. The missing payment server span is not inferred."""
    by_role = {_role(row): row for row in rows}
    if (
        len(rows) != 3
        or len(by_role) != 3
        or len({row["trace_id"] for row in rows}) != 1
        or len({row["span_id"] for row in rows}) != 3
    ):
        raise ValueError("missing or ambiguous RPC path")
    front, checkout, charge = (by_role[name] for name in ("place_client", "place_server", "charge_client"))
    if (
        front["parent_span_id"] in {row["span_id"] for row in rows}
        or checkout["parent_span_id"] != front["span_id"]
        or charge["parent_span_id"] != checkout["span_id"]
    ):
        raise ValueError("broken RPC parent chain")
    return {name: by_role[name]["duration_ns"] for name in sorted(by_role)}


class Capture:
    """Each probe must finish exporting before the next starts. No incomplete runs are scored."""

    def __init__(self, root):
        self.path = root / "spans.jsonl"
        self.snapshot = b""
        self.seen = set()
        self.pairs = []

    def observe(self, sample, timeout=7):
        end = time.monotonic() + timeout
        while True:
            # Windows can briefly deny a concurrent open during atomic replacement.
            try:
                data = self.path.read_bytes()
            except PermissionError:
                if time.monotonic() >= end:
                    raise
                time.sleep(0.025)
                continue
            if not data.startswith(self.snapshot) or (data and not data.endswith(b"\n")):
                raise ValueError("trace snapshot incomplete or replaced")
            rows = [parse_object(line) for line in data[len(self.snapshot) :].splitlines()]
            for row in rows:
                _role(row)
            if len(rows) >= 3:
                measured = link(rows)
                key = rows[0]["trace_id"]
                if key in self.seen:
                    raise ValueError("trace reused for another checkout")
                self.seen.add(key)
                self.snapshot = data
                self.pairs.append((sample, measured))
                return
            if time.monotonic() >= end:
                raise RuntimeError(
                    f"incomplete checkout trace, observed roles {sorted(_role(r) for r in rows)}"
                )
            time.sleep(0.025)

    def finish(self, rows, count):
        # Called after all processes exit. Keep only derived intervals, no tags or identifiers.
        if len(self.pairs) != count or self.path.read_bytes() != self.snapshot:
            raise ValueError("extra, missing or late spans")
        data = {id(sample): measured for sample, measured in self.pairs}
        tickets = {}
        for key, item in sorted(rows.items()):
            tickets[key] = {field: data[id(item[field])] for field in ("sample", "recovery")}
        return {
            "paired_orders": len(self.pairs),
            "spans": len(self.pairs) * 3,
            "unit": "nanoseconds",
            "tickets": tickets,
        }
