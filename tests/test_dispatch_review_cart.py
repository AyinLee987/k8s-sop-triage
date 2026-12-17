"""The offline command only reports positions and enumerated evidence, never draft text."""

import json

import pytest
from test_cart_burst import _group, _pair
from test_cart_claim import _RPC, _msg
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_cart_rpc_rejection import CONVERT
from test_dispatch_review_cli import _invoke, _json
from test_dispatch_review_runs import _data, _error

from scripts import dispatch_review as cli

_EXACT = ["--cart-check", _RPC, "1", "2", "4", "6"]


def _history():
    return [*messages(_page(*_group(10, 11), *_pair(3, 12, CONVERT))), _msg()]


def test_quoted_response_is_a_hint_and_exact_location_is_a_separate_check(tmp_path):
    history = _history()
    hint = _json(tmp_path, history, "--cart-claim")
    assert hint["runs"] == hint["readable"] == hint["supported"] == 1
    assert hint["reviews"][0]["state"] == "count_only"
    checked = _json(tmp_path, history, *_EXACT)
    assert checked["reviews"][0]["state"] == "counterexample"
    assert "readable" not in checked
    text = _invoke(tmp_path, history, *_EXACT).stdout.decode("utf8")
    assert "第 2、4、6 行" in text and "currencyservice.Convert" in text
    assert "不能将全部失败" in text


@pytest.mark.parametrize("mode", [["--cart-claim"], _EXACT])
def test_newer_messages_do_not_affect_selected_answer(mode, tmp_path):
    history = _history()
    earlier = _json(tmp_path, history, *mode)
    history += [{"role": "assistant", "content": "private-retraction"}]
    assert _json(tmp_path, history, "--turn", "2", *mode) == earlier


@pytest.mark.parametrize(
    "mode",
    [
        ["--cart-claim", "--static-checks"],
        ["--cart-claim", "--compare-replies"],
        ["--turn", "1", "--cart-claim"],
        ["--cart-check", _RPC],
        ["--cart-check", _RPC, "1", "2", "4"],
        ["--cart-check", _RPC, "1", "2", "4", "4"],
        ["--cart-check", _RPC, "01", "2", "4", "6"],
        ["--cart-check", "private-alias", "1", "2", "4", "6"],
        ["--cart-check", _RPC, "0", "2", "4", "6"],
        ["--cart-check", _RPC, "1", "2", "4", "5"],
        ["--cart-check", _RPC, "1", "2", "4", "3.0"],
        ["--cart-check", _RPC, "2", "2", "4", "6"],
    ],
)
def test_no_partial_advice_on_bad_modes_or_positions(mode, tmp_path):
    result = _invoke(tmp_path, _history(), *mode)
    assert result.returncode == 2 and not result.stdout and result.stderr


@pytest.mark.parametrize("case", ["token", "dangling", "extra", "approval", "pending", "no_history"])
def test_reject_discontinuous_or_invalid_prefixes(case, tmp_path):
    history = _history()
    if case == "token":
        history[-1]["token_count"] = False
    if case == "dangling":
        history.pop()
    if case == "extra":
        history.insert(-1, history[1])
    if case == "approval":
        history[-1]["pending_approval"] = True
    if case == "pending":
        history[-1]["tool_calls"] = history[0]["tool_calls"]
    if case == "no_history":
        history = history[-1:]
    result = _invoke(tmp_path, history, "--cart-claim")
    assert result.returncode == 2 and not result.stdout


def test_report_parseability_count_is_independent_of_message_support(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    names = tuple(f"FL02-r{i}.json" for i in (1, 2, 3))
    monkeypatch.setattr(cli.trajectory_cost, "FILES", names)
    for n, name in enumerate(names):
        history = _history()
        history[-1]["token_count"] = 53
        if n == 1:
            f = chr(96) * 3
            history[-1]["content"] = (
                f + "text\nprivate-extra\n" + f + "\n" + f + "json\n" + history[-1]["content"] + "\n" + f
            )
        if n == 2:
            history[-1]["content"] = "not a report"
        (tmp_path / name).write_text(
            json.dumps({"messages": history, "result": "unused", "tool_calls": []}), encoding="utf8"
        )
    data = _data(capsys, "--learn", "--cart-claim")
    assert [data[k] for k in ("runs", "readable", "supported")] == [3, 2, 1]
    (note,) = data["reviews"]
    assert note["run"] == "FL02-r1"
    assert _data(capsys, "--run", "FL02-r1", "--cart-claim")["reviews"] == [note]
    _error(capsys, "--learn", *_EXACT)
    _error(capsys, "--learn", "--turn", "2", "--cart-claim")
