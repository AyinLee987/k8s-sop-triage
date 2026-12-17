"""A specific contradiction in the complaint can be visible before any tool runs."""

import json
from copy import deepcopy

import pytest
from test_decision_previews import _history, _run
from test_decision_rank_guard import _TEMPLATES, _TRIPLES, _example

from scripts import decision_previews as cli
from triage import decision_previews, decision_review, population_ranks


@pytest.mark.parametrize("card", [True, False])
@pytest.mark.parametrize("revision", _TEMPLATES)
@pytest.mark.parametrize("checkout", [True, False])
@pytest.mark.parametrize("triple,valid", _TRIPLES)
def test_first_and_last_decision_use_only_the_original_question(card, revision, checkout, triple, valid):
    history, answer = _example(card, revision, triple, checkout)
    original = deepcopy(history)
    first = decision_review.review(history[:2])
    last = decision_review.review([*history, answer])
    assert first["turn"] == 1 and first["state"] == "tools" and last["state"] == "answer"
    assert history == original
    if valid:
        assert "monitor_check" not in first and "monitor_check" not in last
        assert last["symptom_check"]
        return
    assert first["monitor_check"] == last["monitor_check"]
    issue = first["monitor_check"]
    assert set(issue) == {"reason", "fields", "advice"}
    if triple[1] != triple[2]:
        assert issue["reason"] == "same_position" and issue["fields"] == ["p90_ms", "p99_ms"]
    elif triple[0] > triple[1]:
        assert issue["reason"] == "out_of_order" and issue["fields"] == ["p50_ms", "p90_ms"]
    else:
        assert issue["reason"] == "slow_count" and issue["fields"] == ["slow", "p50_ms"]
    assert "symptom_check" not in last and "private" not in repr(issue)
    view = decision_previews.inspect([*history, answer])
    assert view["monitor_check"] == issue and view["answer"] is None


@pytest.mark.parametrize("revision", _TEMPLATES)
def test_checkout_median_above_max_observed_slot(revision):
    history, answer = _example(True, revision, (200, 200, 200), True)
    history[0]["content"] = history[0]["content"].replace("下单请求耗时中位数 200", "下单请求耗时中位数 400")
    issue = decision_review.review([*history, answer])["monitor_check"]
    assert issue["reason"] == "checkout_center"
    assert "checkout_p50_ms" in issue["fields"] and "下单中位数" in issue["advice"]


@pytest.mark.parametrize("mode", ["absent", "unsupported", "withdrawn", "two_users", "range", "malformed"])
def test_unreadable_input_is_not_called_a_contradiction(mode):
    history, answer = _example(True, None, (20, 200, 200), True)
    content = history[0]["content"]
    if mode == "absent":
        history = history[1:]
    elif mode == "unsupported":
        history[0]["content"] = "private"
    elif mode == "withdrawn":
        history.append({"role": "user", "content": "撤回上一条"})
    elif mode == "two_users":
        history.insert(1, deepcopy(history[0]))
    elif mode == "range":
        history[0]["content"] = content.replace("中位数 20 毫秒", f"中位数 {2**52} 毫秒")
    elif mode == "malformed":
        history[0]["content"] = content.replace("90 分位", "missing")
    view = decision_review.review([*history, answer])
    assert "monitor_check" not in view
    if mode not in ("withdrawn", "two_users"):
        assert not population_ranks.conflict({"messages": history})


def test_no_repeated_alert_on_intermediate_tool_turns_and_no_loss_of_independent_previews():
    rows = _history()
    history, _ = _example(True, None, (20, 200, 200), True)
    rows[1] = history[0]
    first, second, last = [decision_review.review(rows[:i]) for i in (3, 5, 8)]
    assert first["monitor_check"] == last["monitor_check"]
    assert second["state"] == "tools" and "monitor_check" not in second
    final = decision_previews.inspect(rows)
    assert final["tool"]["turn"] == 2 and final["answer"]["turn"] == 3
    assert final["monitor_check"] == last["monitor_check"]


def test_cli_can_show_the_monitor_problem_without_any_tool_or_answer_edit():
    history, pending = _example(False, None, (20, 200, 200), True)
    payload = json.dumps({"messages": [*history, pending], "prompt": history[0]["content"]}).encode()
    packet = _run(payload, "--json")
    assert packet.returncode == 0 and not packet.stderr
    result = json.loads(packet.stdout)
    assert not result["selected"] and result["reviews"] == []
    assert result["monitor_checks"][0]["reason"] == "slow_count"
    text = _run(payload).stdout.decode()
    assert text == cli.render(result) + "\n"
    assert "先核对监控摘要" in text and "慢请求数" in text
    assert all(term not in text for term in ("private", "shippingservice", "用户反馈", "visa_electron"))
