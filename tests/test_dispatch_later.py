"""Compare later original requests only after fixing the first draft."""

import json
from copy import deepcopy

import pytest
from test_endpoint_dispatch import CORRECT, SECOND, _bad
from test_endpoint_query import query
from test_log_arguments import FIXED, broken
from test_log_filter_guard import CONFLICT
from test_table_columns import _REPAIRED, _service, _table
from test_table_dispatch import _reduced
from test_tool_localization_query import _raw
from test_trajectory_cost import result

from scripts import dispatch_budget as study


def _calls(messages):
    return [row for m in messages for row in m.get("tool_calls") or ()]


def _later(messages, policy="fields", isolated=True):
    before = deepcopy(messages)
    counts = study._later(messages, study.scan(messages), policy, isolated)
    assert messages == before
    return counts


@pytest.mark.parametrize(
    "mode", ["same", "omitted", "irrelevant", "different", "wrong", "unknown", "twice", "empty", "absent"]
)
def test_count_later_matches_and_unknowns_independently(mode):
    tail = [] if mode == "absent" else [[query(CORRECT)]] * (1 + int(mode == "twice"))
    messages = _raw([_bad()], [query(SECOND)], *tail)["messages"]
    if tail:
        fn = _calls(messages)[2]["function"]
        params = json.loads(fn["arguments"])
        if mode == "omitted":
            del params["label_selector"]
        if mode == "irrelevant":
            params["kind"] = "other"
        if mode == "different":
            params["jq_expr"] += " "
        if mode == "empty":
            params["field_selector"] = ""
        fn["arguments"] = "bad" if mode == "unknown" else json.dumps(params)
        if mode == "wrong":
            fn["name"] = "kubernetes_tabular_query"
            messages[-2]["name"] = fn["name"]
    row = _later(messages)
    assert row["candidates"] == 1
    assert row["matches"] == {"same": 1, "twice": 2, "omitted": 1}.get(mode, 0)
    assert row["with_later_match"] == int(row["matches"] > 0)
    assert row["unreadable"] == int(mode == "unknown")
    assert row["quote_matches"] == 0


@pytest.mark.parametrize("count", [0, 1, 2])
def test_later_quote_coverage_does_not_apply_to_strict_fields(count):
    messages = _raw(*[[result(params=FIXED)] for _ in range(1 + count)])["messages"]
    _calls(messages)[0]["function"]["arguments"] = broken()
    assert not _later(messages)
    row = _later(messages, "all")
    assert row["candidates"] == 1 and row["quote_matches"] == row["matches"] == count


@pytest.mark.parametrize("isolated", [True, False])
def test_sibling_controls_adoption_not_the_future_match(isolated):
    messages = _raw([_service()], [result(params=CONFLICT), _reduced()], [_table("services", _REPAIRED)])[
        "messages"
    ]
    row = _later(messages, isolated=isolated)
    assert row["candidates"] == row["matches"] == int(not isolated)


def test_first_candidate_cannot_read_the_suffix(monkeypatch):
    messages = _raw([_bad()], [query(SECOND)], [query(CORRECT)])["messages"]
    events = study.scan(messages)
    original = study.dispatch_draft.prepare
    seen = []

    def check(prefix, **kwargs):
        assert len(_calls(prefix)) == 2 and prefix[-1]["role"] == "assistant"
        assert "token_count" not in prefix[-1]
        seen.append(True)
        return original(prefix, **kwargs)

    monkeypatch.setattr(study.dispatch_draft, "prepare", check)
    assert study._later(messages, events, "fields", True)["matches"] == 1 and seen == [True]


@pytest.mark.parametrize("mode", ["later", "sibling", "invalid", "other", "unrelated"])
def test_original_sources_count_each_earlier_request_once(mode):
    if mode == "sibling":
        messages = _raw([query(CORRECT), query(CORRECT)])["messages"]
    elif mode == "other":
        messages = _raw([result(params=FIXED)], [result(params=FIXED)])["messages"]
    else:
        messages = _raw([query(CORRECT)], [query(SECOND if mode == "unrelated" else CORRECT)])["messages"]
    if mode == "invalid":
        _calls(messages)[0]["function"]["arguments"] = "bad"
    stats = study._rechecks(messages)
    assert stats["queries"] == (0 if mode == "other" else 2)
    assert stats["supported_sources"] == stats["queries"] - int(mode == "invalid")
    assert stats["with_later_match"] == int(mode == "later")


def test_aggregate_cli_no_request_data_or_run_ids(monkeypatch, capsys):
    messages = _raw([_bad()], [query(SECOND)], [query(CORRECT)])["messages"]
    monkeypatch.setattr(study.dispatch_review, "_inputs", lambda _: iter([("private-run", messages)]))
    monkeypatch.setattr(study.trajectory_cost, "FILES", ("private-run.json",))
    study.main(["--later"])
    out = capsys.readouterr().out
    assert not any(term in out for term in ("private", "function", "arguments", "peers", "jq_expr"))
    data = json.loads(out)
    assert data["runs"] == 1 and data["original_queries"]["with_later_match"] == 0
    assert all(item["matches"] == 1 for item in data["drafts"].values())
