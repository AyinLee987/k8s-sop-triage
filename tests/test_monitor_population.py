"""The observation boundary uses only already visible rows and the original user summary."""

import io
import json
from copy import deepcopy

import pytest
from test_monitor_log_scope import _case, _feed, _new, _page

from scripts import decision_stream
from triage import monitor_log_scope
from triage import monitor_population as scope


def _order(i, duration=12, *, status=200, method="POST", **extra):
    params, text = _page(status, f"private-order-{i}")
    row, _, footer = text.partition("\n")
    data = json.loads(row)
    data.update(
        {
            "http.req.method": method,
            "http.req.path": "/cart/checkout",
            "http.resp.took_ms": duration,
        }
    )
    data.update(extra)
    return params, json.dumps(data) + "\n" + footer


def _review(messages):
    original = deepcopy(messages)
    note = scope.inspect(messages)
    assert original == messages and note == scope.inspect(tuple(messages))
    raw = json.dumps(note, ensure_ascii=False)
    assert not any(
        value in raw
        for value in (
            "private",
            "/cart",
            "http.req",
            "session",
            "2025-",
            "frontend-",
            "namespace",
        )
    )
    if note["state"] != "check_scope":
        assert scope.review(messages) is None
    else:
        assert note == scope.review(messages)
        assert sum(r["distinct"] for r in note["sources"]) == note["visible"]
        assert max(note["count_min"], note["rank_min"]) == note["unaccounted_min"]
        assert "故障原因" in note["advice"]
    return note


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "duration,n,counts,ranks",
    [(12, 5, 1, 1), (502, 5, 0, 1), (500, 9, 1, 5), (1000, 1, 0, 1)],
)
def test_visible_duration_and_count_constraints_can_overlap(
    duration, n, counts, ranks, reverse
):
    messages = _case([_order(i, duration) for i in range(n)], reverse=reverse)
    assert monitor_log_scope.review(messages) is None
    note = _review(messages)
    assert note["state"] == "check_scope" and note["through_turn"] == 1
    assert note["count_min"] == counts and note["rank_min"] == ranks
    assert note["sources"] == [
        {"issued": i + 1, "turn": 1, "first_line": 1, "distinct": 1} for i in range(n)
    ]


def test_threshold_with_duplicates_and_no_partial_parallel_results():
    base = [_order(i) for i in range(4)]
    data = _case(base, [_order(1), _order(4)], reverse=True)
    assert _review(data[:6])["state"] == "no_verified_excess"
    assert _review(data[:-1])["state"] == "invalid"
    note = _review(data)
    assert note["visible"] == 5 and note["through_turn"] == 2
    assert note["excess"] == [
        {"kind": "fast_orders", "capacity": 4, "count": 5, "excess": 1}
    ]
    assert [s["issued"] for s in note["sources"]] == [1, 2, 3, 4, 6]


@pytest.mark.parametrize("change", [179, 180, "12", 12.0, True, -1, None])
def test_later_conflicting_completion_retires_the_identity(change):
    history = _case([_order(i) for i in range(5)], [_order(1, change)])
    assert _review(history[:-2])["unaccounted_min"] == 1
    after = _review(history)
    assert after["state"] == "no_verified_excess" and after["visible"] == 4


@pytest.mark.parametrize("code", [302, 404])
def test_checkout_differences_between_monitor_templates_are_not_positive_witnesses(
    code,
):
    history = _case([_order(i, status=code) for i in range(10)])
    assert _review(history)["state"] == "unavailable"


@pytest.mark.parametrize(
    "bad",
    [
        "no_summary",
        "override",
        "new_question",
        "edited",
        "missing",
        "wrong_id",
        "truncated",
    ],
)
def test_unavailable_or_damaged_history_never_proves_an_excess(bad):
    data = _case([_order(i) for i in range(5)])
    if bad == "no_summary":
        data[0]["content"] = "private"
    if bad == "override":
        data[0]["content"] += "\n" + data[0]["content"]
    if bad == "new_question":
        data.insert(0, {"role": "user", "content": "private"})
    if bad == "edited":
        data[-1]["content"] = data[-1]["content"].replace("frontend-", "another-")
    if bad == "missing":
        data.pop()
    if bad == "wrong_id":
        data[-1]["tool_call_id"] = "other"
    if bad == "truncated":
        data[-1]["content"] = data[-1]["content"][:-30]
    assert _review(data)["state"] in ("unavailable", "invalid", "no_verified_excess")


def test_host_clears_on_new_conflicts_or_compressed_history():
    data = _case([_order(i) for i in range(5)], [_order(1, 17)])
    guard = _new()
    prefix = data[:-2]
    assert guard.population_scope(prefix, compacted=False) is None
    assert not _feed(guard, prefix[:1], prefix[1])[0]
    assert guard.population_scope(prefix, compacted=False) == _review(prefix)
    assert guard.population_scope(prefix, compacted=True) is None
    edited = deepcopy(prefix)
    edited[0]["content"] += " "
    assert guard.population_scope(edited, compacted=False) is None
    assert not _feed(guard, prefix, data[-2])[0]
    assert guard.population_scope(data, compacted=False) is None


def test_independent_wire_lines_and_incompatible_modes():
    data = _case([_order(1, 1000)])
    output = io.BytesIO()
    lines = json.dumps(data).encode() + b"\n[bad]\n"
    assert (
        decision_stream.serve(
            io.BytesIO(lines), output, population_scope=True, limit=len(lines)
        )
        == 0
    )
    first, second = [json.loads(line) for line in output.getvalue().splitlines()]
    assert first == {"sequence": 1, "review": _review(data)}
    assert second == {"sequence": 2, "review": {"state": "invalid", "version": 1}}
    for other in ("paired_issues", "monitor_scope", "log_selection", "address_states"):
        with pytest.raises(ValueError):
            decision_stream.serve(
                io.BytesIO(),
                output,
                population_scope=True,
                limit=len(lines),
                **{other: True},
            )
