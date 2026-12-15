"""Offline checks for the harness. Run scripts/log_window_repro.py separately for the pinned source test."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import log_window_repro as repro


def test_source_pin_matches_runner_and_covers_every_upstream_file():
    dockerfile = Path(__file__).resolve().parents[1] / "docker/runner.Dockerfile"
    [commit] = re.findall(r"(?m)^ARG HOLMES_REF=([0-9a-f]{7,40})$", dockerfile.read_text(encoding="utf8"))
    assert len(repro.SHA) == 40 and repro.SHA.startswith(commit)
    assert set(repro.HASHES) == {"utils.py", "logging_utils/logging_api.py", "kubernetes_logs.py"}
    assert all(re.fullmatch(r"[a-f0-9]{64}", digest) for digest in repro.HASHES.values())


def test_missing_or_modified_source_is_never_executed(tmp_path, capsys):
    with pytest.raises(ValueError, match="missing"):
        repro.reproduce(tmp_path)
    for name in repro.HASHES:
        path = tmp_path / "holmes/plugins/toolsets" / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text("raise AssertionError('unverified input ran')", encoding="utf8")
    with pytest.raises(ValueError, match="digest"):
        repro.reproduce(tmp_path)
    with pytest.raises(SystemExit) as err:
        repro.main(["--source", str(tmp_path)])
    assert err.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "incomplete" in captured.err


def test_paired_cases_hold_data_constant_and_include_an_offset_control():
    [narrow, offset, wide] = repro.CASES[:3]
    assert repro._input(narrow) == repro._input(offset) == repro._input(wide)
    assert narrow.end - narrow.start == 330
    for raw in repro._input(narrow).splitlines():
        prefix, stamp, body = raw.split(" ", 2)
        assert prefix == "[frontend-synthetic/server]"
        assert stamp == json.loads(body)["timestamp"]
        assert repro._at(narrow.start) < stamp < repro._at(narrow.end)
    assert datetime.fromisoformat(repro._at(narrow.start)) == datetime.fromisoformat(
        repro._at(offset.start, offset.offset_h)
    )
    assert narrow.returned == offset.returned == () and wide.returned == (0, 1, 2)


def test_opposite_clock_and_boundary_examples_are_distinguishable():
    cases = {case.name: case for case in repro.CASES}
    assert len(cases) == 8
    for name in ("early_boundary", "cross_second", "clock_source"):
        case = cases[name]
        in_app = tuple(i for i, (_, stamp) in enumerate(case.clocks) if case.start <= stamp <= case.end)
        assert in_app != case.returned
    case = cases["missing_prefix_time"]
    assert repro._input(case).split(" ", 1)[1].startswith("{")


@pytest.mark.parametrize(
    "data",
    [
        "",
        "Matched: 3 logs\nDisplay: Showing all 1 filtered logs",
        "Matched: 0 logs\nDisplay: Showing all 0 filtered logs",
    ],
)
def test_runner_rejects_an_empty_result_with_missing_or_wrong_filter_counts(data):
    def fake_tool(tool, params):
        assert params.limit == 20 and params.filter == "synthetic event"
        assert not tool._fetch_kubectl_logs(params, previous=True)
        assert len(tool._fetch_kubectl_logs(params, previous=False).splitlines()) == 3
        return SimpleNamespace(status="no_data", data=data)

    api = SimpleNamespace(
        FetchPodLogsParams=SimpleNamespace,
        fetch_pod_logs=fake_tool,
        _parse_kubectl_logs=lambda _self, text: text,
    )
    with pytest.raises(ValueError):
        repro.run_case(api, repro.CASES[0])
