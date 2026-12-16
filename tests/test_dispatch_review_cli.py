"""Isolated process tests for the stdin-only interface. Every transcript is synthetic."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from test_endpoint_dispatch import SECOND, _bad
from test_endpoint_query import query
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET, result

from triage import dispatch_review

_CLI = Path(__file__).resolve().parents[1] / "scripts" / "dispatch_review.py"


def _turns():
    scope = {"label": "app=private-marker"}
    return ([_bad(), _service(**scope)], [_reduced(**scope), query(SECOND)], [result(params=CONFLICT)])


def _invoke(folder, messages, *args):
    raw = messages if isinstance(messages, bytes) else json.dumps(messages, ensure_ascii=False).encode()
    proc = subprocess.run(
        [sys.executable, "-B", "-I", "-S", str(_CLI), "--stdin", *args],
        check=False,
        input=raw,
        capture_output=True,
        timeout=30,
        cwd=folder,
    )
    assert not list(folder.iterdir())
    output = (proc.stdout + proc.stderr).decode("utf-8")
    for private in (
        SECRET,
        "private-",
        "jq_expr",
        ".metadata.name",
        ".endpoints",
        ".spec.ports",
        "SYNTH_1",
        "tool_call_id",
        "invalid array index",
        "Cannot index",
        "Traceback",
    ):
        assert private not in output
    return proc


def _json(folder, messages, *args):
    proc = _invoke(folder, messages, "--json", *args)
    assert proc.returncode == 0 and not proc.stderr
    return json.loads(proc.stdout)


def test_selected_turn_matches_pending_prefix_even_when_all_later_bodies_change(tmp_path):
    batches = _turns()
    prefix = _prefix(*batches[:2])
    expected = dispatch_review.plan(prefix).summary()
    assert [item["category"] for item in expected["items"]] == ["table_columns", "endpoint"]
    pending = _json(tmp_path, prefix, "--turn", "2")
    assert pending["reviews"] == [expected]
    complete = _raw(*batches)["messages"]
    assert _json(tmp_path, complete, "--turn", "2") == pending
    for message in complete[len(prefix) :]:
        message["content"] = "private-后续结果"
    assert _json(tmp_path, complete, "--turn", "2") == pending


def test_replay_counts_all_requests_and_emits_only_batches_with_notices(tmp_path):
    messages = _raw(*_turns())["messages"]
    report = _json(tmp_path, messages)
    assert [r["turn"] for r in report["reviews"]] == [2, 3]
    assert [report["counts"][k] for k in ("requests", "notices", "previews")] == [5, 3, 2]
    text = _invoke(tmp_path, messages)
    assert text.returncode == 0 and not text.stderr
    notes = [item["advice"] for row in report["reviews"] for item in row["items"]]
    assert len(notes) == 3 and all(note in text.stdout.decode("utf-8") for note in notes)


def test_quiet_turn_can_be_selected_explicitly(tmp_path):
    report = _json(tmp_path, _raw(*_turns())["messages"], "--turn", "1")
    assert report["reviews"] == [dispatch_review.plan(_prefix(_turns()[0])).summary()]
    assert report["counts"]["notices"] == 0


@pytest.mark.parametrize(
    "payload,args",
    [
        (b'{"messages": [{"role":"assistant","content":"private-answer"}]}', []),
        (b'[{"role":"private-shadow","role":"assistant","content":"done"}]', []),
        (b'[{"role":"assistant","content":"private-\xff"}]', []),
        (b'[{"role":"assistant","content":"private-answer"}]', ["--turn", "2"]),
    ],
)
def test_invalid_input_or_unknown_turn_returns_only_a_sanitized_error(tmp_path, payload, args):
    proc = _invoke(tmp_path, payload, "--json", *args)
    assert proc.returncode == 2 and not proc.stdout and proc.stderr.strip()


def test_a_late_conflict_cannot_publish_an_earlier_partial_report(tmp_path):
    prefix = _prefix(*_turns())
    prefix[-1]["tool_calls"][0]["id"] = prefix[2]["tool_calls"][0]["id"]
    proc = _invoke(tmp_path, prefix, "--json")
    assert proc.returncode == 2 and not proc.stdout and proc.stderr.strip()
