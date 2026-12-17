"""The original answer gets its own review even after a much earlier tool prompt."""

import json
import subprocess
import sys
from copy import deepcopy

import pytest
from test_cart_slice_draft import _logs
from test_decision_qualification import _pending
from test_decision_scope import _scenario
from test_diagnosis_draft import answer, broken
from test_dispatch_budget import _quote
from test_dispatch_draft_mixed import _mixed
from test_dispatch_review_mixed import _other
from test_log_filter_guard import CONFLICT
from test_table_columns import _service
from test_table_dispatch import _prefix, _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import decision_previews as cli
from scripts.cart_slice_dispatch import _batch
from triage import decision_previews as views


def _check(messages, **options):
    before = deepcopy(messages)
    data = views.inspect(messages, **options)
    assert before == messages
    assert all(
        key not in repr(data)
        for key in (
            "private",
            "SYNTH_1",
            "shippingservice",
            "visa_electron",
            "tool_call",
            "jq_expr",
            "arguments",
        )
    )
    return data


def _history():
    rows = _raw([_service()], [_other(), _reduced()])["messages"]
    rows[-1] = {"role": "assistant", "content": answer(broken()), "reasoning_content": "private"}
    return rows


@pytest.mark.parametrize("scope", views.SCOPES)
def test_first_tool_stays_anchored_as_the_answer_becomes_available(scope):
    rows = _history()
    early = _check(rows[:-3], scope=scope)
    note = _check(rows, scope=scope)
    assert early["last"] == "tools" and early["answer"] is None
    assert early["tool"] == note["tool"]
    if scope == "answer":
        assert note["tool"] is None
    else:
        assert note["tool"] == {
            "turn": 2,
            "issued": 3,
            "position": 2,
            "kind": "table_fields",
            "sibling_notices": 0,
        }
    assert note["last"] == "answer" and note["turns"] == 3
    assert note["answer"]["turn"] == 3 and note["answer"]["kind"] == "punctuation"
    assert note["answer"]["detail"]["locations"]


@pytest.mark.parametrize("wrapped", [False, True])
def test_position_and_global_ordinal_are_different(wrapped):
    rows = [*_logs(), _batch("shippingservice", wrapped, False)]
    note = _check(rows)
    assert note["tool"]["position"] == (1 if wrapped else 2)
    assert note["tool"]["issued"] == (2 if wrapped else 3)
    assert note["tool"]["kind"] == "caller_ports"


@pytest.mark.parametrize("mode", ["sibling", "quote", "multiple"])
def test_broad_and_isolated_limits(mode):
    rows = {
        "sibling": _prefix([_service()], [result(params=CONFLICT), _reduced()]),
        "quote": _quote(),
        "multiple": _mixed()[0],
    }[mode]
    assert _check(rows)["tool"] is None
    assert _check(rows, scope="answer")["tool"] is None
    broad = _check(rows, scope="all")["tool"]
    if mode == "multiple":
        assert broad is None
    else:
        assert broad["sibling_notices"] == int(mode == "sibling")


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("mode", ["original", "missing", "other"])
def test_show_only_verified_wording_coordinates_and_flag_unavailable_previews(card, mode):
    history, report = _scenario(card)
    prompt = {"original": history[0]["content"], "missing": None, "other": "private"}[mode]
    note = _check([*history, _pending(report, True)], prompt=prompt)
    assert note["wording_hint_only"] == (mode != "original")
    if mode == "original":
        view = note["answer"]
        assert view["kind"] == "wording" and view["turn"] == 2
        assert view["source"]["issued"] == view["source"]["returned"] == 1
        assert view["source"]["completion_lines"]
        assert (view["error_line"] is not None) == card
        assert ("错误行" in cli._answer(view)) == card
        assert view["span"]["removed_bytes"] > 0 and view["span"]["inserted_bytes"] > 0
    else:
        assert not note["answer"]


@pytest.mark.parametrize("mode", ["paused", "signature", "last", "role", "after", "cache", "invalid"])
def test_no_partial_report_even_if_an_earlier_draft_was_visible(mode):
    rows = _history()
    if mode == "paused":
        rows[0]["pending_approval"] = True
    if mode == "signature":
        rows[-1]["thought_signature"] = "private"
    if mode == "last":
        rows.pop()
    if mode == "role":
        rows.insert(0, {"role": "not-a-role"})
    if mode == "after":
        rows.append(deepcopy(rows[-1]))
    if mode == "cache":
        rows[-1]["token_count"] = True
    if mode == "invalid":
        rows[0] = None
    assert _check(rows) is None


def _run(data, *args):
    return subprocess.run(
        [sys.executable, "-B", "-I", "-S", "scripts/decision_previews.py", "--stdin", *args],
        input=data,
        capture_output=True,
        timeout=25,
        check=False,
    )


@pytest.mark.parametrize("extra", [[], ["--scope", "answer"], ["--scope", "all"]])
def test_stdio_summary_shares_tool_and_answer_in_one_row(extra):
    data = json.dumps(_history()).encode()
    report = _run(data, *extra, "--json")
    assert report.returncode == 0 and not report.stderr and b"private" not in report.stdout
    note = json.loads(report.stdout)
    assert note["selected"] == note["answers"] == len(note["reviews"]) == 1
    assert note["both"] == note["tools"] == int("answer" not in extra)
    assert "run" not in note["reviews"][0]
    text = _run(data, *extra)
    assert not text.stderr and text.stdout.decode().splitlines() == cli.render(note).splitlines()


@pytest.mark.parametrize(
    "data", [b"{}", b"\xff", b'{"messages":[],"messages":[]}', b'{"messages":[],"passed":true}']
)
def test_reject_invalid_or_graded_payload(data):
    report = _run(data)
    assert report.returncode == 2 and not report.stdout and b"private" not in report.stderr
