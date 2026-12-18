"""Post-reply selection checks see only the synthetic message history through the latest batch."""

import json
from copy import deepcopy

import pytest
from test_log_handoff_pages import empty, page, record

from triage import log_preview, log_selection


def _history(*pages, batch=1):
    history = record(*pages)["messages"][:-1]
    recent = history[-2 * batch :]
    calls = [m["tool_calls"][0] for m in recent[::2]]
    return [*history[: -2 * batch], {"role": "assistant", "tool_calls": calls}, *reversed(recent[1::2])]


def _inspect(history):
    before = deepcopy(history)
    report = log_selection.inspect(history)
    assert before == history
    text = json.dumps(report, ensure_ascii=False)
    for secret in ("private", "opaque", "frontend-", "boutique", "tool_call_id", "2026-", "-60"):
        assert secret not in text
    return report


def _reviewed(history, turn=1):
    report = _inspect(history)
    notices = report["notices"]
    assert report == {"version": 1, "state": "reviewed", "through_turn": turn, "notices": notices}
    assert isinstance(notices, list)
    for item in notices:
        assert isinstance(item["advice"], str) and item["advice"].strip()
    return [{k: v for k, v in item.items() if k != "advice"} for item in notices]


def test_latest_batch_uses_issue_positions_despite_reverse_arrival_and_gaps():
    history = _history(
        ("success", page(limit=None)),
        ("success", page(limit=1)),
        ("success", page(excluded=0)),
        ("no_data", empty(40, 12, 5, multi=True)),
        batch=3,
    )
    assert _reviewed(history, 2) == [
        {
            "issued": 2,
            "position": 1,
            "total": 1200,
            "matched": 120,
            "excluded": 8,
            "available": 32,
            "shown": 1,
            "multiple_containers": False,
        },
        {
            "issued": 4,
            "position": 3,
            "total": 40,
            "matched": 12,
            "excluded": 5,
            "available": 0,
            "shown": 0,
            "multiple_containers": True,
        },
    ]


def test_explicit_success_and_no_data_without_include_and_without_a_clock():
    history = _history(
        ("success", page(total=20, include=None, excluded=2, available=18, limit=None, window=False)),
        ("no_data", empty(4, 4, 4, filter=None, start_time=None)),
        batch=2,
    )
    history[1]["status"] = "no_data"
    history[2].update(status="success", return_code=0)
    a, b = _reviewed(history)
    assert (a["matched"], a["excluded"], a["shown"]) == (20, 2, 18)
    assert (b["matched"], b["excluded"], b["shown"]) == (4, 4, 0)


def test_identical_include_and_exclude_are_consistent_if_the_entire_match_set_was_removed():
    history = _history(("no_data", empty(10, 4, 4, filter="null")))
    (notice,) = _reviewed(history)
    assert notice["matched"] == notice["excluded"] == 4
    assert notice["available"] == notice["shown"] == 0
    history[-1]["status"] = "success"
    assert _reviewed(history) == []


def test_case_variants_of_the_literal_must_remove_every_matching_line():
    invalid = _history(
        ("no_data", empty(10, 4, 3, filter="NuLL")),
        ("success", page(include="NULL")),
        batch=2,
    )
    assert _reviewed(invalid) == []
    valid = _history(("no_data", empty(10, 4, 4, filter="nULl")))
    assert "换时间窗" in _inspect(valid)["notices"][0]["advice"]


def test_retained_case_insensitive_match_contradicts_the_exclusion_even_with_consistent_totals():
    params, body = page()
    row, _, footer = body.partition("\n")
    body = row.replace("private-pattern", "private-pattern NullPointerException") + "\n" + footer
    assert _reviewed(_history(("success", (params, body)))) == []


@pytest.mark.parametrize(
    "latest",
    [
        ("success", page(excluded=0)),
        ("no_data", empty(10, 4, 0)),
        ("success", page(exclude=None, excluded=0)),
        ("success", page(exclude="null|noise")),
        ("no_data", empty(10, 4, 3, exclude_filter="null ")),
        ("success", page(include="null")),
        ("no_data", empty(10, 4, 3, filter="null")),
    ],
)
def test_no_carry_over_for_zero_removals_other_filters_or_impossible_counts(latest):
    history = _history(("success", page()), latest)
    assert len(_reviewed(history[:2])) == 1
    assert _reviewed(history, 2) == []


@pytest.mark.parametrize(
    "change",
    [
        "bare",
        "no_echo",
        "echo",
        "metadata_id",
        "metadata_name",
        "request",
        "status",
        "failed",
        "error",
        "code",
        "clipped",
        "source",
        "remaining",
        "double_exclusion",
    ],
)
def test_content_conflict_disqualifies_that_reply_without_borrowing_its_siblings_receipt(change):
    params, text = page()
    history = _history(("success", (params, text)), ("no_data", empty(9, 3, 2)), batch=2)
    reply = history[-1]
    if change == "bare":
        reply["content"] = text
    elif change == "no_echo":
        reply["content"] = reply["content"].split("\n", 1)[1]
    elif change == "request":
        history[0]["tool_calls"][0]["function"]["arguments"] = json.dumps({**params, "limit": 9})
    elif change == "status":
        reply["status"] = "no_data"
    elif change == "failed":
        reply["status"] = "error"
    elif change == "error":
        reply["error"] = "private error"
    elif change == "code":
        reply["return_code"] = False
    else:
        old, new = {
            "echo": ('"exclude_filter": "null"', '"exclude_filter": null'),
            "metadata_id": ('"tool_call_id": "0"', '"tool_call_id": "1"'),
            "metadata_name": ('"tool_name": "fetch_pod_logs"', '"tool_name": "other"'),
            "clipped": (text.splitlines()[0], log_preview.TRUNCATION_PREFIX),
            "source": ("- Pod: " + params["pod_name"], "- Pod: frontend-other"),
            "remaining": ("Remaining: 32 logs", "Remaining: 112 logs"),
            "double_exclusion": ("Excluded: 8 logs", "Excluded: 8 logs\n     → Excluded: 8 logs"),
        }[change]
        assert reply["content"].count(old) == 1
        reply["content"] = reply["content"].replace(old, new)
    (survivor,) = _reviewed(history)
    assert (survivor["position"], survivor["issued"], survivor["excluded"]) == (2, 2, 2)


def test_outer_identity_or_incomplete_history_invalidates_the_inventory():
    complete = _history(("success", page()), ("no_data", empty(6, 5, 2)), batch=2)
    wrong_name = deepcopy(complete)
    wrong_name[1]["name"] = "other"
    shadow = deepcopy(complete)
    shadow[-1]["params"] = {}
    late = _history(("success", page()), ("no_data", empty(6, 5, 2)))
    late[1], late[2] = late[2], late[1]
    for history in (
        [],
        complete[:-1],
        [*complete, {"role": "assistant", "content": "private answer"}],
        [*complete, complete[-1]],
        wrong_name,
        shadow,
        late,
    ):
        assert _inspect(history) == {"version": 1, "state": "invalid"}
