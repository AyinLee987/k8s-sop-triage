"""Batch Go controls for repeated, superficially identical frontend failures."""

from __future__ import annotations

from triage import holmes_io
from triage.log_time import timestamp_ns

from . import cart_returns, catalog_path

_TEST = "TestQuoteBatch"
SIZES = (8, 8, 38)
MODES = ("homogeneous", "one", "mixed")
_CYCLE = ("handler", "payment", "interceptor", "after", "client", "recommendation", "recover_both")
_EVENTS = ("request started", "view user cart", "request error", "request complete")


def _require(ok):
    if not ok:
        raise ValueError("unverified multi-request quote capture")


def _expected(mode, i, n):
    if mode == "one" and i == n - 1:
        name = "recover_both"
    elif mode == "mixed":
        name = _CYCLE[i % len(_CYCLE)]
    else:
        name = "handler"
    if name == "recover_both":
        return {**cart_returns._reference({"case": "client"}), "case": name, "method_return": "Unimplemented"}
    return cart_returns._reference({"case": name})


def _check_log(lines, obs, i):
    for j, event in enumerate(_EVENTS):
        pos = 4 * i + j
        text = lines[pos]
        _require(type(text) is str and text.splitlines() == [text])
        row = holmes_io.parse_object(text)
        _require(
            row["message"] == event and row["session"] == "viewer" and row["http.req.id"] == f"example-{i + 1}"
        )
        _require(row["http.req.method"] == "GET" and row["http.req.path"] == "/cart")
        _require(timestamp_ns(row["timestamp"]) == timestamp_ns("2025-01-01T00:00:01Z") + pos * 1_000_000)
        _require(row["severity"] == ("error" if j == 2 else "debug"))
        if j == 2:
            _require(row["error"] == obs["error"])
        else:
            _require("error" not in row)
        if j == 3:
            size = row["http.resp.bytes"]
            _require(type(size) is int and size > 0)
            _require(type(row["http.resp.status"]) is int and row["http.resp.status"] == 500)
            _require(type(row["http.resp.took_ms"]) is int and row["http.resp.took_ms"] == 4)
        else:
            _require("http.resp.status" not in row)


def _validate(groups):
    _require(type(groups) is list and len(groups) == len(SIZES) * len(MODES))
    first = {}
    for j, group in enumerate(groups):
        size, mode = SIZES[j // len(MODES)], MODES[j % len(MODES)]
        _require(type(group) is dict and group.keys() == {"lines", "observations"})
        lines, rows = group["lines"], group["observations"]
        _require(type(lines) is list and len(lines) == 4 * size and type(rows) is list and len(rows) == size)
        for i, obs in enumerate(rows):
            _require(holmes_io._same_json(obs, _expected(mode, i, size)))
            _check_log(lines, obs, i)
        _require(lines == first.setdefault(size, lines))


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        result = catalog_path._read_result(proc, _TEST, "QUOTE_BATCH ")
    _validate(result)
    return result
