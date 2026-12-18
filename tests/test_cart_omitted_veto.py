"""The optional null may expose contradictions, never new positive witnesses."""

import json
from copy import deepcopy

import pytest
from cart_omission_replay import KINDS, POSITIONS, scenario, trial

from triage import cart_request_review as index
from triage import tool_coach


@pytest.mark.parametrize("position", POSITIONS)
@pytest.mark.parametrize("kind", KINDS)
def test_only_the_serializer_default_changes(position, kind):
    expected = ("checked", 3, 2)
    if kind in ("success", "identity", "other_pod"):
        expected = ("idle", 0, 0)
    if kind == "echo":
        expected = ("invalid", 0, 0)
    if kind == "partial":
        expected = ("checked", 3, 1)
    assert trial(position, kind, False) == trial(position, kind, True) == expected


@pytest.mark.parametrize("kind", ["duplicate", "independent", "other_pod", "success", "identity"])
def test_veto_is_separate_from_positive_admission(kind):
    history = scenario("before", kind, True)
    before = deepcopy(history)
    req = history[0]["tool_calls"][0]
    assert "exclude_filter" not in json.loads(req["function"]["arguments"])
    assert index._page(req, history[1]) is None
    assert index._page(req, history[1], fill_log_default=True) is not None
    assert index.review(history[:2])["verified_frontend_pages"] == 0
    view = index.review(history)
    assert view["verified_frontend_pages"] == 1
    assert view["distinct_requests"] == (3 if kind in ("duplicate", "independent") else 0)
    arrivals = tool_coach._arrivals(history, latest_only=False)
    pages, facts, _ = index._read_pages(arrivals)
    assert (pages, facts) == index._read_pages(arrivals[1:])[:2]
    assert history == before


@pytest.mark.parametrize("corrupt", ["footer", "echo", "missing", "extra", "wrong_type"])
def test_no_other_parameter_is_defaulted_or_repaired(corrupt):
    hist = scenario("before", corrupt if corrupt in ("footer", "echo") else "success", True)
    fn = hist[0]["tool_calls"][0]["function"]
    args = json.loads(fn["arguments"])
    if corrupt == "missing":
        args.pop("limit")
        hist[1]["content"] = hist[1]["content"].replace(', "limit": 3', "", 1)
    if corrupt == "extra":
        args["ignored"] = None
        hist[1]["content"] = hist[1]["content"].replace("}. The tool", ', "ignored": null}. The tool', 1)
    if corrupt == "wrong_type":
        args["exclude_filter"] = False
        hist[1]["content"] = hist[1]["content"].replace('"exclude_filter": null', '"exclude_filter": false', 1)
    fn["arguments"] = json.dumps(args)
    assert index.review(hist)["outcomes"] == {"unresolved_500": 3}
