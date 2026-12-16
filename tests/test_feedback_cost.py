"""Cost reports describe one selected feedback mode, even for verified zero-hint runs."""

import csv
import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest
from test_cart_experiment import tagged
from test_endpoint_feedback import CASES, archived
from test_log_arguments import broken, trace
from test_trajectory_cost import SECRET, fixture, result

from scripts import trajectory_cost as cost
from triage import cart_experiment, cart_feedback, endpoint_feedback, log_arguments


def _record(mode):
    if mode is None:
        return fixture([result()])
    if mode == "cart":
        return tagged()
    if mode == "endpoint":
        return dict(archived(CASES[0][0]), prompt_version="v4")
    raw = trace(later=[])
    reply = raw["messages"][1]
    reply.update(
        name="fetch_pod_logs", content=reply["content"] + log_arguments.hint(log_arguments.diagnose(broken()))
    )
    base = fixture([result(status="error")])
    raw.update({k: v for k, v in base.items() if k not in ("messages", "tool_calls")})
    raw.update(log_feedback_mode=log_arguments.HINT_MODE, prompt_version="v4")
    for msg in raw["messages"]:
        msg["token_count"] = 10 if msg["role"] == "tool" else 4
    return raw


def _write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")
    return path


@pytest.mark.parametrize(
    "mode,version",
    [("cart", cart_feedback.MODE), ("endpoint", endpoint_feedback.MODE), ("log", log_arguments.HINT_MODE)],
)
@pytest.mark.parametrize("history", ["messages", "conversation_history", "both"])
def test_explicit_experiment_cost_uses_recorded_tokens_and_labels_every_export(
    tmp_path, capsys, mode, version, history
):
    raw = _record(mode)
    if history == "both":
        raw["conversation_history"] = deepcopy(raw["messages"])
    elif history != "messages":
        raw[history] = raw.pop("messages")
    saved = deepcopy(raw)
    usage, events = cost.audit(raw, horizon=0)
    assert raw == saved and len(events) == 1
    path = tmp_path / cost.FILES[0]
    _write(path, raw)
    out = tmp_path / "audit"
    assert cost.main([str(path), "--out", str(out), "--horizon", "0", "--feedback", mode]) == 0
    streams = capsys.readouterr()
    printed = json.loads(streams.out)
    text = (out / "report.md").read_text(encoding="utf8")
    data = json.loads((out / "summary.json").read_bytes())
    with (out / "calls.csv").open(encoding="utf8", newline="") as stream:
        (event,) = csv.DictReader(stream)
    expected = {"mode": version}
    if mode != "log":
        expected.update(verified_hints=1, runs_with_hints=1)
    assert data["feedback"] == data["by_run"][path.stem]["feedback"] == printed["feedback"] == expected
    assert data["usage"] == printed["usage"] == usage
    assert event.pop("feedback_mode") == version and version in text
    assert event.pop("run") == path.stem and event == {k: str(v) for k, v in events[0].items()}
    assert json.loads(path.read_bytes()) == saved
    exported = str(printed) + text + str(data) + str(event) + streams.err
    for private in (
        SECRET,
        cart_feedback.KEY,
        endpoint_feedback.KEY,
        "[日志参数复核]",
        cart_feedback._HINTS["ping"],
    ):
        assert private not in exported


def _empty():
    raw = fixture()
    raw.update(
        {cart_experiment.MODE: cart_feedback.MODE}, prompt_version="v4", result=raw["messages"][-1]["content"]
    )
    return raw


def test_group_counts_retain_zero_trigger_investigations_in_denominator(tmp_path):
    for i, name in enumerate(cost.FILES):
        _write(tmp_path / name, tagged() if i % 3 == 1 else _empty())
    report, rows = cost.analyze(tmp_path, feedback="cart")
    assert report["runs"] == 24 and report["usage"]["total_tokens"] == 24 * 122
    assert report["feedback"] == {"mode": cart_feedback.MODE, "verified_hints": 8, "runs_with_hints": 8}
    assert len(rows) == 8 and all(r["feedback_mode"] == cart_feedback.MODE for r in rows)
    for run in report["by_run"].values():
        assert run["feedback"]["mode"] == cart_feedback.MODE
        assert run["feedback"]["verified_hints"] == run["tools"]["calls"]


def test_standalone_no_site_packages_or_model_for_zero_hint_cost(tmp_path):
    path = tmp_path / cost.FILES[0]
    _write(path, _empty())
    out = tmp_path / "out"
    run = subprocess.run(
        [
            sys.executable,
            "-B",
            "-I",
            "-S",
            str(Path(cost.__file__).resolve()),
            str(path),
            "--out",
            str(out),
            "--feedback",
            "cart",
        ],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=15,
    )
    group = json.loads(run.stdout)["feedback"]
    assert group == {"mode": cart_feedback.MODE, "verified_hints": 0, "runs_with_hints": 0}
    assert (out / "calls.csv").read_bytes() == b""
