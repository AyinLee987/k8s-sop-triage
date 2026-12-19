"""Synthetic spelling controls. No jq engine and no saved investigations."""

import json
from copy import deepcopy

import pytest

from scripts import drift_ready_defaults as screen


def _request(expr, kind="endpointslices", name="kubernetes_jq_query"):
    return {"function": {"name": name, "arguments": json.dumps({"jq_expr": expr, "kind": kind})}}


def _history(*calls):
    return [
        {"role": "user", "content": "ready // true"},
        {"role": "assistant", "tool_calls": list(calls)},
        {"role": "tool", "content": "private"},
        {"role": "assistant", "content": "ready // true"},
    ]


@pytest.mark.parametrize(
    "kind",
    [
        "EndpointSlice",
        " endpointslices ",
        "endpointslices.discovery.k8s.io",
        "EndpointSlice.discovery.k8s.io",
    ],
)
def test_text_is_counted_per_request_only_with_the_specified_resource(kind):
    rows = _history(
        _request(".conditions .ready // \n true, .conditions.ready // true", kind),
        _request(".ready // false", kind),
        _request(".ready", kind),
        _request(".name // 1", kind),
        _request(".conditions.ready // true", "endpoints"),
        _request(".conditions.ready // true", "xendpointslices.discovery.k8s.io"),
        _request(".conditions.ready // true", name="other"),
    )
    before = deepcopy(rows)
    counts = screen.count(rows)
    assert rows == before
    assert counts == {
        "calls": 7,
        "jq": 6,
        "other_jq": 2,
        "jq_unreadable": 0,
        "slice_jq": 4,
        "ready_text": 3,
        "fallback_text": 3,
        "both": 2,
        "true_text": 1,
        "false_text": 1,
        "direct_true": 1,
        "list_fallback": 0,
    }


def test_broad_counter_does_not_claim_to_prove_readiness_semantics():
    counts = screen.count(
        _history(
            _request('".conditions.ready // true"'),
            _request("# .conditions.ready // false"),
            _request('{ready:.conditions.ready, other:(.other // "private")}'),
            _request(".ready // falsehood"),
            _request(".conditions.ready // truevalue"),
        )
    )
    assert counts["both"] == 5
    assert counts["direct_true"] == counts["true_text"] == counts["false_text"] == 1
    assert "private" not in repr(counts)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "[]",
        "not json",
        '{"kind":"endpointslices"}',
        '{"kind":"endpointslices","jq_expr":false}',
        '{"kind":"endpointslices","kind":"services","jq_expr":"."}',
        '{"kind":"","jq_expr":"ready // true"}',
    ],
)
def test_unreadable_rows_stay_in_the_counts(raw):
    bad = _request(".")
    bad["function"]["arguments"] = raw
    stats = screen.count(_history(bad))
    assert stats["calls"] == stats["jq"] == stats["jq_unreadable"] == 1
    assert not stats["slice_jq"] and not stats["other_jq"]


def test_investigations_do_not_count_multiple_hits_twice(monkeypatch):
    h = _history(*[_request(".conditions.ready // true")] * 898)
    monkeypatch.setattr(screen.redecision, "histories", lambda: iter([("test", h, range(898))]))
    monkeypatch.setattr(screen.redecision.trajectory_cost, "FILES", ("synthetic",))
    result = screen.collect()
    assert result["requests"]["both"] == 898 and result["investigations"]["both"] == 1


_MEMBERS = ".items[] | {peers: [(.endpoints // [])[] | {flag:.conditions.ready,ip:.addresses}]}"


def test_only_the_list_has_a_fallback():
    stats = screen.count(_history(_request(_MEMBERS)))
    assert stats["list_fallback"] == stats["both"] == 1 and stats["direct_true"] == 0


@pytest.mark.parametrize(
    "other",
    [
        _MEMBERS.replace(".conditions.ready", "(.conditions.ready // true)"),
        _MEMBERS.replace(".conditions.ready", ".conditions.serving"),
        _MEMBERS.replace("(.endpoints // [])", ".endpoints").replace(
            ".conditions.ready", "(.conditions.ready // true)"
        ),
        _MEMBERS.replace(".endpoints", ".other"),
        _MEMBERS.replace(".conditions.ready", ".conditions.ready, flag:.addresses"),
        json.dumps(_MEMBERS),
        "# " + _MEMBERS,
    ],
)
def test_unproven_fallback_stays_unresolved(other):
    assert screen.count(_history(_request(other)))["list_fallback"] == 0
