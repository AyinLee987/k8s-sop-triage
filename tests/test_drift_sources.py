"""An error cannot be promoted into an explanation by matching a service string."""

import json
from copy import deepcopy

import pytest
from test_log_arguments import FIXED, SECRET
from test_tool_followup_log import example

from scripts import drift_sources


def _result(*args, title="shippingservice", why="日志无错误", **kwargs):
    history = example(*args, **kwargs)["messages"]
    history[-1]["content"] = json.dumps(
        {"root_causes": [], "not_causes": [{"object": title, "why": why}]}, ensure_ascii=False
    )
    return history


def _audit(history):
    before = deepcopy(history)
    view = drift_sources.inspect(history)
    assert before == history and len(view["actions"]) == 1
    rendered = json.dumps(view)
    for hidden in (
        FIXED["pod_name"],
        SECRET,
        "private-row-marker",
        "tool_call_id",
        "shippingservice",
        "frontend",
    ):
        assert hidden not in rendered
    return view["actions"][0]


def test_literal_identifier_and_exact_name_still_do_not_prove_reliance():
    history = _result(why="无可用数据 0")
    row = _audit(history)
    assert row["id_literal"]
    assert row["log"]["report"]["mentions"][0]["id"] == "not_causes.0"
    assert not row["log"]["report"]["narrow_log_denials"]
    assert row["log"]["peers"] == [
        {"issued": 2, "turn": 2, "visible_from": 3, "phase": "later", "state": "nonempty"}
    ]


def test_another_service_in_a_reason_is_not_a_target_log_denial():
    log = _audit(_result(why="frontend 日志无错误"))["log"]
    assert log["report"]["mentions"][0]["mentions_logs"]
    assert not log["report"]["narrow_log_denials"]
    assert _audit(_result())["log"]["report"]["narrow_log_denials"] == ["not_causes.0"]


def test_different_pod_or_broken_receipt_supplies_no_alternate_page():
    log = _audit(_result({"pod_name": "shippingservice-z"}))["log"]
    assert not log["peers"]
    history = _result()
    history[-2]["content"] = "malformed"
    assert not _audit(history)["log"]["peers"]


def test_parallel_page_published_after_request_is_not_a_reaction():
    history = _result(same_turn=True)
    assert _audit(history)["log"]["peers"][0]["phase"] == "parallel"
    i = next(i for i, m in enumerate(history) if m["role"] == "tool")
    history[i], history[i + 1] = history[i + 1], history[i]
    assert _audit(history)["log"]["peers"][0]["issued"] == 2


def test_unreadable_answer_keeps_the_action_but_has_no_claims():
    history = _result()
    history[-1]["content"] = "{"
    assert _audit(history)["log"]["report"] is None
    with pytest.raises(ValueError):
        drift_sources.inspect(history[:-2])
