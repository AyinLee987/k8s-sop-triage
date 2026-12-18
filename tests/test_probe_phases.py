"""Independently check the virtual-time gRPC controls and local-only overlay."""

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_checkout_context import _source

from experiments.business import checkout_context as context
from experiments.business import probe_phases as phases


def _rows():
    return [
        {
            "phase": phase,
            "connected": dialed,
            "accepted": accepted,
            "checked": checked,
            "dial_ns": dial * 1_000_000,
            "total_ns": total * 1_000_000,
        }
        for phase, dialed, accepted, checked, dial, total in [
            ("ready", 1, 1, 1, 0, 0),
            ("dial", 0, 0, 0, 1000, 1000),
            ("dial", 1, 1, 0, 1000, 1000),
            ("health", 1, 1, 1, 0, 1000),
            ("ready", 1, 1, 1, 650, 650),
            ("ready", 1, 1, 1, 0, 650),
            ("health", 1, 1, 1, 650, 1000),
            ("ready", 1, 1, 1, 650, 1300),
            ("ready", 1, 1, 1, 400, 800),
        ]
    ]


def test_dial_and_check_are_separate_with_one_deadline():
    rows = _rows()
    before = deepcopy(rows)
    result = phases.summarize(rows)
    assert rows == before
    assert result["in_memory"] and result["virtual_clock"] and result["grpc_go"] == "1.71.0"
    assert result["timeout_ms"] == 1000
    cases = result["cases"]
    early, late = cases["before_transport"], cases["accepted_not_dispatched"]
    assert early["phase"] == late["phase"] == "dial"
    assert early["connected"] == early["accepted"] == early["checked"] == late["checked"] == 0
    assert late["accepted"] == late["connected"] == cases["health_only"]["checked"] == 1
    assert (
        cases["dispatch_650"]["phase"]
        == cases["health_650"]["phase"]
        == cases["shared_400"]["phase"]
        == "ready"
    )
    assert [k for k, v in cases.items() if v["new_health_budget"]] == ["fresh_650"]
    assert cases["shared_650"]["phase"] == cases["health_only"]["phase"] == "health"
    assert cases["shared_650"]["after_dial_ms"] == 350
    assert cases["fresh_650"]["after_dial_ms"] == 650
    assert cases["fresh_650"]["phase"] == "ready" and cases["fresh_650"]["elapsed_ms"] == 1300


@pytest.mark.parametrize("index", range(9))
@pytest.mark.parametrize("field", list(_rows()[0]))
def test_check_every_observed_count_result_and_clock(index, field):
    rows = _rows()
    rows[index][field] = "unknown" if field == "phase" else rows[index][field] + 1
    with pytest.raises(ValueError):
        phases.summarize(rows)


@pytest.mark.parametrize("fault", ["swap", "repeated", "short", "extra", "flag", "float", "tuple", "field"])
def test_controls_are_ordered_and_typed(fault):
    rows = _rows()
    if fault == "swap":
        rows[1], rows[2] = rows[2], rows[1]
    if fault == "repeated":
        rows[6] = rows[7]
    if fault == "short":
        rows.pop()
    if fault == "extra":
        rows.append(rows[8])
    if fault == "flag":
        rows[1]["checked"] = False
    if fault == "float":
        rows[6]["total_ns"] = 1e9
    if fault == "tuple":
        rows = tuple(rows)
    if fault == "field":
        rows[2]["private"] = 1
    with pytest.raises(ValueError):
        phases.summarize(rows)


def test_overlay_runs_only_local_health_service(tmp_path, monkeypatch):
    src, original = _source(tmp_path, monkeypatch)
    before = original.read_bytes()
    runs = []

    def run(cmd, *, cwd, env, **opts):
        assert env["GOPROXY"] == env["GOSUMDB"] == env["GOWORK"] == "off"
        assert (cwd / "main.go").read_bytes() == before and cwd != original.parent
        assert "-run=^TestCheckoutProbePhases$" in cmd and "-count=1" in cmd
        (mapping,) = [Path(v.partition("=")[2]) for v in cmd if v.startswith("-overlay=")]
        overlay = json.loads(mapping.read_bytes())["Replace"]
        assert list(overlay) == [
            str(cwd / k) for k in ("checkout_context_test.go", "checkout_probe_phases_test.go")
        ]
        assert all(Path(v).is_file() for v in overlay.values())
        runs.append(cwd)
        payload = "PROBE_PHASES " + json.dumps(_rows()) + "\n"
        events = [
            {"Test": "TestCheckoutProbePhases", "Action": "output", "Output": s}
            for s in [payload[:256], payload[256:]]
        ]
        events.append({"Test": "TestCheckoutProbePhases", "Action": "pass"})
        return SimpleNamespace(returncode=0, stdout="".join(json.dumps(e) + "\n" for e in events).encode())

    monkeypatch.setattr(context.subprocess, "run", run)
    assert phases.run(src) == phases.summarize(_rows())
    assert original.read_bytes() == before and len(runs) == 1 and not runs[0].exists()


def test_failures_hide_detail(tmp_path, monkeypatch, capsys):
    def fail(*_):
        raise RuntimeError("private-detail")

    monkeypatch.setattr(phases, "run", fail)
    with pytest.raises(SystemExit) as exc:
        phases.main(["--source", str(tmp_path)])
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not captured.out
    assert captured.err == "Could not verify local gRPC phase controls.\n"
