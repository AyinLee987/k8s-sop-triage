"""Preserve both issue and archive order without exposing names, arguments or logs."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange, sequence
from test_service_projection_guards import base

from scripts import quote_coach_replay as cli


def sample():
    raw = sequence("same_decision", peer="paymentservice")
    raw["messages"][1]["content"] = raw["messages"][1]["content"].replace("Unavailable", "Unimplemented")
    return raw


def test_one_reference_per_event_even_when_archive_order_is_reversed():
    raw = sample()
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    review = cli.review(raw)
    assert raw == before
    a, b = review["notes"]
    assert a["caller"][0]["issued"] == 1 and a["caller"][0]["call"] == 3
    assert not b["caller"][0]["first_reference"]
    assert b["shared"][0]["issued"] == 3 and b["shared"][0]["call"] == 1
    runs = {"FL02-r1": review}
    summary = cli.summarize(runs)
    assert summary == {
        "runs": 1,
        "turns": 3,
        "decisions": 2,
        "with_advice": 1,
        "first_or_changed": 2,
        "references": 3,
        "different_position": 2,
        "repeated_app": 0,
    }
    report = {"summary": summary, "reviews": runs}
    text = cli.render(report)
    assert text.count("GetQuote") == 1
    for token in ("private", "tool_call_id", "server: ", "192.0.2.", "slice-query", "targetRef", "frontend-"):
        assert token not in text + json.dumps(report)


def test_prior_config_keeps_its_original_visible_round_even_when_advice_starts_later():
    raw = sample()
    first, reply, query, a, b, final = raw["messages"]
    raw["messages"] = [query, a, b, first, reply, final]
    review = cli.review(raw)
    (note,) = review["notes"]
    assert note["decision"] == 3 and note["action"] == "receiver"
    assert note["selector"][0]["visible_from"] == 2
    assert note["selector"][0]["first_reference"] and note["shared"][0]["first_reference"]
    assert cli.summarize({"run": review})["references"] == 3


def test_repeated_selector_and_later_conflict_are_different_decisions():
    raw = sample()
    for index in range(2):
        args, data = base()
        if index:
            data["results"][0]["selector"]["app"] = "shippingservice"
        req, reply, entry = _exchange(args, data, f"later-{index}")
        raw["messages"][-1:-1] = [req, reply]
        raw["tool_calls"].append(entry)
    run = cli.review(raw)
    assert [n["action_changed"] for n in run["notes"]] == [True, True, False, True]
    assert run["notes"][-1]["action"] == "versions"
    assert cli.summarize({"run": run})["repeated_app"] == 1


def test_saved_results_and_final_output_do_not_supply_the_advice():
    raw = sample()
    baseline = cli.review(raw)
    for c in raw["tool_calls"]:
        c["result"] = {"status": "error", "error": "private"}
    raw["result"] = raw["messages"][-1]["content"] = "unfinished {"
    assert cli.review(raw) == baseline
    raw["num_compactions"] = 1
    with pytest.raises(ValueError):
        cli.review(raw)
