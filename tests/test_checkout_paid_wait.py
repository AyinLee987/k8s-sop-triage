"""A successful order's original message timing cannot identify a single slow RPC."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_checkout_context import _source

from experiments.business import checkout_context as context
from experiments.business import checkout_paid_wait as replay


def _rows():
    out = []
    for wait in (183_000_000, 868_000_000):
        for i in range(10):
            spans = [0] * 9
            if i:
                spans[i - 1] = wait
            out.append(
                {
                    "paid_ns": wait if 1 <= i <= 6 else 0,
                    "tail_ns": wait if i >= 7 else 0,
                    "charge_start_ns": wait if 1 <= i <= 5 else 0,
                    "client_ns": spans,
                    "server_ns": list(spans),
                }
            )
    return out


def test_only_the_matching_call_separates_the_two_conversions():
    rows = _rows()
    before = deepcopy(rows)
    note = replay.summarize(rows)
    assert rows == before
    assert note["orders"] == 20 and note["controls"] == 2 and note["checked_calls"] == 180
    assert len(note["batches"]) == 2
    for batch, wait in zip(note["batches"], (183, 868), strict=True):
        assert batch["paid_ms"] == [wait] * 6 + [0] * 3
        assert batch["charge_start_ms"] == [wait] * 5 + [0] * 4
        assert batch["tail_ms"] == [0] * 6 + [wait] * 3
        views = batch["views"]
        assert [(v["distinct"], v["isolated_steps"]) for v in views.values()] == [
            (2, 0),
            (3, 1),
            (8, 7),
            (9, 9),
        ]
        assert views["log_intervals"]["ambiguous"] == [note["steps"][:6], note["steps"][6:]]
        assert views["charge_start"]["ambiguous"] == [note["steps"][:5], note["steps"][6:]]
        assert views["per_method"]["ambiguous"] == [["Convert(item)", "Convert(shipping)"]]
        assert not views["per_call"]["ambiguous"]


@pytest.mark.parametrize("index", range(20))
@pytest.mark.parametrize("key", ["paid_ns", "charge_start_ns", "tail_ns", "client_ns", "server_ns"])
def test_each_clock_and_order_is_verified_independently(index, key):
    rows = _rows()
    if key in ("client_ns", "server_ns"):
        rows[index][key][index % 9] += 1
    else:
        rows[index][key] += 1
    with pytest.raises(ValueError):
        replay.summarize(rows)


@pytest.mark.parametrize(
    "fault",
    ["swap", "missing", "duplicate", "extra_key", "wrong_units", "bool", "no_calls", "short", "tuple", "stale"],
)
def test_do_not_mix_controls_conditions_or_unknown_fields(fault):
    rows = _rows()
    if fault == "swap":
        rows[3], rows[5] = rows[5], rows[3]
    if fault == "missing":
        rows.pop()
    if fault == "duplicate":
        rows[11] = rows[0]
    if fault == "extra_key":
        rows[8]["private"] = 1
    if fault == "wrong_units":
        rows[1]["client_ns"][0] = rows[1]["server_ns"][0] = rows[1]["paid_ns"] = rows[1]["charge_start_ns"] = (
            183
        )
    if fault == "bool":
        rows[6]["charge_start_ns"] = False
    if fault == "no_calls":
        rows[0]["client_ns"] = None
    if fault == "short":
        rows[2]["server_ns"].pop()
    if fault == "tuple":
        rows[16]["client_ns"] = tuple(rows[16]["client_ns"])
    if fault == "stale":
        rows[19] = rows[9]
    with pytest.raises(ValueError):
        replay.summarize(rows)


def test_local_overlay_does_not_change_the_original_convert_context(tmp_path, monkeypatch):
    src, original = _source(tmp_path, monkeypatch)
    before = original.read_bytes()
    runs = []

    def run(cmd, *, cwd, env, **opts):
        assert env["GOPROXY"] == env["GOSUMDB"] == env["GOWORK"] == "off"
        assert (cwd / "main.go").read_bytes() == before and cwd != original.parent
        assert "-run=^TestCheckoutPaidWait$" in cmd and "-count=1" in cmd
        (mapping,) = [Path(v.partition("=")[2]) for v in cmd if v.startswith("-overlay=")]
        overlay = json.loads(mapping.read_bytes())["Replace"]
        assert list(overlay) == [
            str(cwd / k) for k in ("checkout_context_test.go", "checkout_paid_wait_test.go")
        ]
        assert all(Path(v).is_file() for v in overlay.values())
        runs.append(cwd)
        payload = "CHECKOUT_PAID_WAIT " + json.dumps(_rows()) + "\n"
        events = [
            {"Test": "TestCheckoutPaidWait", "Action": "output", "Output": s}
            for s in [payload[:512], payload[512:]]
        ]
        events.append({"Test": "TestCheckoutPaidWait", "Action": "pass"})
        return SimpleNamespace(returncode=0, stdout="".join(json.dumps(e) + "\n" for e in events).encode())

    monkeypatch.setattr(context.subprocess, "run", run)
    assert replay.run(src) == replay.summarize(_rows())
    assert original.read_bytes() == before and len(runs) == 1 and not runs[0].exists()


def test_failed_experiment_does_not_echo_the_request(monkeypatch, tmp_path, capsys):
    def fail(*_):
        raise RuntimeError("private-detail")

    monkeypatch.setattr(replay, "run", fail)
    with pytest.raises(SystemExit):
        replay.main(["--source", str(tmp_path)])
    result = capsys.readouterr()
    assert not result.out and "private-detail" not in result.err and str(tmp_path) not in result.err
