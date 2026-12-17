"""Observe the same GetQuote before and after recovery callbacks in a fresh Go run."""

from __future__ import annotations

from triage import holmes_io

from . import cart_filter, cart_returns, catalog_path, quote_linked

_TEST = "TestQuoteRecovery"
_UN = "Unimplemented"
# Base determines the full caller-visible contract. The last three codes
# are independent checks on the actual callbacks, in return order.
_RECOVERY = {
    "recover_both": ("client", _UN, "OK", "OK"),
    "recover_server": ("ok", _UN, "OK", "OK"),
    "recover_client": ("ok", _UN, _UN, _UN),
    "recover_after": ("ok", "OK", _UN, _UN),
}


def _require(ok):
    if not ok:
        raise ValueError("invalid quote recovery capture")


def _validate(rows, older):
    _require(type(rows) is list and len(rows) == len(_RECOVERY) + len(cart_returns._CASES))
    original, added = {}, {}
    for row in rows:
        _require(type(row) is dict and row.keys() == {"observation", "lines"})
        obs = row["observation"]
        _require(type(obs) is dict and type(obs.get("case")) is str)
        name = obs["case"]
        _require(name not in original and name not in added)
        if name in _RECOVERY:
            added[name] = row
        else:
            original[name] = row
    _require(original.keys() == cart_returns._CASES.keys() and added.keys() == _RECOVERY.keys())
    quote_linked._validate(list(original.values()), older)
    for name, (base, method, dispatch, inner) in _RECOVERY.items():
        expected = {
            **original[base]["observation"],
            "case": name,
            "method_return": method,
            "dispatch_return": dispatch,
            "inner_client": inner,
        }
        _require(holmes_io._same_json(added[name]["observation"], expected))
        _require(holmes_io._same_json(added[name]["lines"], original[base]["lines"]))


def capture(source):
    with catalog_path._run_fixture(source, _TEST) as (_, proc):
        rows = catalog_path._read_result(proc, _TEST, "QUOTE_RECOVERY ")
    _validate(rows, cart_filter.capture(source))
    return rows
