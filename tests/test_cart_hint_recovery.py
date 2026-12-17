"""Wholly synthetic archives. No tool execution, model or historical input."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_retry import close_window, sample
from test_cart_experiment import tagged
from test_cart_feedback import Call
from test_cart_feedback_retry import _history
from test_cart_hint_order import _conversation, _parallel
from test_cart_retry_evidence import _error, _retry, pair_pages
from test_cart_rpc_rejection import CONVERT, PRIVATE, QUOTE
from test_log_funnel import POD, page
from test_visible_failures import CODE, MS, REQ, STAMP

from triage import (
    cart_experiment,
    cart_feedback,
    cart_hint_followup,
    cart_hint_recovery,
)


def _open(*rows, limit=3, omitted=0, clock="2026-01-02T14:03:01Z", include="request complete|rpc error"):
    total = len(rows) + omitted
    params, text = page(
        total=total,
        matched=total,
        excluded=0,
        available=total,
        include=include,
        exclude=None,
        limit=limit,
        window=False,
    )
    assert len(rows) == min(total, limit)
    lines = [r if isinstance(r, str) else json.dumps(r) for r in rows]
    body = "\n".join([*lines, text.split("\n", len(rows))[-1]])
    return close_window(params, body, clock=clock)


def _archive(*pages):
    """Some replies are deliberately ineligible for a hint, yet can contradict earlier pages."""
    data = _history(*pages)
    data.update({cart_experiment.MODE: cart_feedback.MODE, "prompt_version": "v4"})
    for i, call in enumerate(data["tool_calls"]):
        req = data["messages"][2 * i]["tool_calls"][0]
        if trial := cart_feedback.trial(req, Call(call), retry=True):
            data["messages"][2 * i + 1].update(trial[1])
    return data


def _audit(data):
    before = deepcopy(data)
    rows = cart_hint_recovery.audit(data)
    assert data == before
    text = json.dumps(rows, allow_nan=False)
    for forbidden in (
        PRIVATE,
        POD,
        "synthetic-",
        "private-",
        "2026-",
        "http.req",
        "tool_call",
        "request complete",
        "LOG QUERY METADATA",
        "exclude_filter",
        "rpc error",
        "health",
        '"ping"',
        "session",
    ):
        assert forbidden not in text
    return rows


def _one(data):
    (result,) = _audit(data)
    return result


def _changed_window(observation):
    args, body = observation
    start = "2026-01-02T14:00:01Z"
    return {**args, "start_time": start}, body.replace(args["start_time"], start)


@pytest.mark.parametrize("history", ["messages", "conversation_history", "both"])
@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize(
    "reason, rpc",
    [(QUOTE + " ping", "shippingservice.GetQuote"), (CONVERT + " unhealthy", "currencyservice.Convert")],
)
def test_an_open_retry_can_supply_new_evidence_without_matching_the_hint(history, reverse, reason, rpc):
    first = sample(removed=1)
    second = _open(_error(error=reason), first[1].splitlines()[0])
    data = tagged(first, second)
    if reverse:
        data["tool_calls"].reverse()
    if history != "messages":
        data["conversation_history"] = deepcopy(data["messages"])
        if history == "conversation_history":
            del data["messages"]
    source, later = (2, 1) if reverse else (1, 2)
    assert cart_hint_followup.audit(data)[0]["match"] == "no_exact_request"
    assert _one(data) == {
        "hints": [{"call": source, "turn": 1, "visible_from": 2, "completion_line": 1}],
        "state": "recovered",
        "evidence": {
            "call": later,
            "turn": 2,
            "visible_from": 3,
            "completion_line": 2,
            "error_line": 1,
            "rpc": rpc,
            "code": "Unavailable",
            "method": "open",
            "hint_call": source,
        },
    }


def test_already_paired_without_a_ping_hint_is_outside_this_check():
    _, second = pair_pages()
    assert _audit(tagged(second)) == []


def test_multiple_hints_and_repeated_replies_are_one_request_and_one_first_recovery():
    first, second = pair_pages()
    data = tagged(first, first, second, second, first)
    row = _one(data)
    assert row["state"] == "recovered"
    assert [h["call"] for h in row["hints"]] == [1, 2, 5]
    assert row["evidence"]["method"] == "narrow"
    assert row["evidence"]["call"] == 3
    assert row["evidence"]["hint_call"] == 1


def test_an_exact_edit_beats_an_older_different_limit_at_the_same_scope():
    first, second = pair_pages()
    a, b = [({**params, "limit": 4}, text) for params, text in (first, second)]
    row = _one(tagged(first, a, b))
    assert row["evidence"]["method"] == "narrow" and row["evidence"]["hint_call"] == 2


@pytest.mark.parametrize("status", ["error", "no_data"])
def test_matching_request_without_a_verified_reply_does_not_recover(status):
    data = tagged(*pair_pages())
    data["tool_calls"][1]["result"].update(status=status, data="")
    data["messages"][3].update(status=status, content="private-unavailable")
    row = _one(data)
    assert row["state"] == "unresolved" and "evidence" not in row


def test_hint_itself_needs_a_closed_query_clock():
    first, second = pair_pages()
    future = first[0], first[1].replace("14:03:00Z", "14:01:53Z")
    assert future != first
    for pages in [(future,), (future, second)]:
        row = _one(tagged(*pages))
        assert row["state"] == "unverified" and "evidence" not in row


@pytest.mark.parametrize("reverse", [False, True])
def test_parallel_and_prior_evidence_cannot_be_recovered_again(reverse):
    first, second = pair_pages()
    data = tagged(first, second, second)
    _parallel(data, 0, reverse=reverse)
    row = _one(data)
    assert row["state"] == "already_visible" and row["evidence"]["call"] == 2
    row = _one(tagged(second, first, second))
    assert row["state"] == "already_visible" and row["evidence"]["call"] == 1


@pytest.mark.parametrize("reverse", [False, True])
def test_delayed_source_cannot_take_credit_for_an_already_issued_query(reverse):
    data = tagged(*pair_pages())
    a, left, b, right, final = data["messages"]
    extra = {"role": "assistant", "content": "private-continue"}
    _conversation(data, a, b, left, extra, right, final)
    if reverse:
        data["tool_calls"].reverse()
    row = _one(data)
    assert row["state"] == "issued_before_hint"
    assert row["hints"][0]["visible_from"] == 3
    assert row["evidence"]["turn"] == 2 and row["evidence"]["visible_from"] == 4


def test_a_pending_earlier_request_wins_a_visibility_tie_against_an_actual_followup():
    first, second = pair_pages()
    data = tagged(first, second, second)
    a, left, b, right, c, late, final = data["messages"]
    _conversation(data, a, b, left, c, late, right, final)
    row = _one(data)
    assert row["state"] == "issued_before_hint" and row["evidence"]["call"] == 2


def test_choose_first_visible_pair_not_first_sent_or_first_archived():
    first, second = pair_pages()
    data = tagged(first, second, second)
    a, left, b, right, c, late, final = data["messages"]
    extra = {"role": "assistant", "content": "private-continue"}
    _conversation(data, a, left, b, c, late, extra, right, final)
    row = _one(data)
    assert row["state"] == "recovered"
    assert row["evidence"]["call"] == 3 and row["evidence"]["visible_from"] == 4


def test_a_later_matching_window_must_be_visible_when_the_retry_was_issued():
    first, second = pair_pages()
    data = tagged(_changed_window(first), first, second)
    assert _one(data)["evidence"]["hint_call"] == 2
    a, left, b, right, c, late, final = data["messages"]
    _conversation(data, a, left, b, c, right, late, final)
    row = _one(data)
    assert row["state"] == "unverified" and "evidence" not in row


def test_local_conflict_does_not_hide_other_requests_or_turn_missing_rows_into_success():
    first = sample(limit=5, available=3, removed=2)
    a, b, c = first[1].splitlines()[:3]
    wrong = _error(**{REQ: "synthetic-1", "session": "another-browser"})
    followup = _open(_error(error=CONVERT), a, wrong, b, c, limit=5)
    results = _audit(_archive(first, followup))
    assert [r["state"] for r in results] == ["recovered", "conflict", "unresolved"]
    assert [r["hints"][0]["completion_line"] for r in results] == [1, 2, 3]
    assert all("evidence" not in row for row in results[1:])


@pytest.mark.parametrize("which", ["session", "duration", "error", "start", "duplicate", "pod", "ambiguous"])
def test_later_visible_conflict_withdraws_earlier_positive_evidence(which):
    first, second = pair_pages()
    line = first[1].splitlines()[0]
    old = json.loads(line)
    conflict = {
        "session": _open(_error(session="another-browser"), line),
        "duration": _open({**old, MS: 11}),
        "error": _open(_error(error=CONVERT)),
        "start": _open({**old, "message": "request started", "timestamp": STAMP + "042Z"}, include=None),
        "duplicate": _open(_error(), _error(), line),
        "pod": _open(line),
        "ambiguous": _open(line[:-1] + ', "http.resp.status": 500}'),
    }[which]
    if which == "pod":
        args, body = conflict
        conflict = {**args, "pod_name": "frontend-other"}, body.replace(POD, "frontend-other")
    assert _one(_archive(first, second))["state"] == "recovered"
    row = _one(_archive(first, second, conflict))
    assert row["state"] == "conflict" and "evidence" not in row


@pytest.mark.parametrize(
    "mode",
    [
        "other",
        "reverse",
        "no_error",
        "only_error",
        "time",
        "code",
        "severity",
        "truncated",
        "split",
        "no_followup",
        "probe",
    ],
)
def test_no_same_page_proof_stays_unresolved(mode):
    first = sample()
    old = first[1].splitlines()[0]
    pages = {
        "other": [_open(_error(**{REQ: "another"}), old)],
        "reverse": [_open(old, _error())],
        "no_error": [_open(old)],
        "only_error": [_open(_error())],
        "time": [_open(_error(timestamp=STAMP + "042000001Z"), old)],
        "code": [_open(_error(**{CODE: 503}), old)],
        "severity": [_open(_error(severity="info"), old)],
        "truncated": [_open(old, limit=1, omitted=1)],
        "split": [_open(_error()), _open(old)],
        "no_followup": [],
        "probe": [_open({"message": "probe", "path": "/ping"}, old, include=None)],
    }[mode]
    row = _one(_archive(first, *pages))
    assert row["state"] == "unresolved" and "evidence" not in row


def test_visible_pair_on_a_page_with_omissions_is_only_evidence_for_that_request():
    first = sample(available=2, removed=1)
    later = _open(_error(), first[1].splitlines()[0], limit=2, omitted=1)
    a, b = _audit(_archive(first, later))
    assert a["state"] == "recovered" and a["evidence"]["method"] == "other"
    assert b["state"] == "unresolved" and "evidence" not in b


@pytest.mark.parametrize("mode", ["window", "future", "clock", "different_bytes", "excluded", "wrong_include"])
def test_a_visible_rpc_alone_does_not_certify_the_same_comparison(mode):
    first, second = pair_pages()
    done = first[1].splitlines()[0]
    if mode == "window":
        second = _changed_window(second)
    elif mode == "future":
        second = _open(_error(), done, clock="2026-01-02T14:01:30Z")
    elif mode == "clock":
        second = _open(_error(), done, clock="2026-01-02T14:02:59Z")
    elif mode == "different_bytes":
        second = _open(_error(), json.dumps(json.loads(done), sort_keys=True))
    elif mode == "excluded":
        second = _retry([_error(error=QUOTE + " ping"), done])
    else:
        second = _open(_error(), done, include="request complete")
    row = _one(_archive(first, second))
    assert row["state"] == "unverified" and "evidence" not in row


@pytest.mark.parametrize("damage", ["mode", "assignment", "history", "header", "body", "alias", "broken"])
def test_bad_feedback_history_never_becomes_a_clean_zero(damage):
    data = tagged(*pair_pages())
    if damage == "mode":
        data.pop(cart_experiment.MODE)
    elif damage == "assignment":
        data[cart_experiment.COUNT] = 2
    elif damage == "history":
        data["conversation_history"] = data["messages"][:-1]
    elif damage == "header":
        data["messages"][1]["content"] = data["messages"][1]["content"].replace(
            cart_feedback._HINTS["ping"], "private"
        )
    elif damage == "body":
        data["tool_calls"][1]["result"]["data"] += PRIVATE
    elif damage == "alias":
        data["tool_calls"][1]["result"]["name"] = "private"
    else:
        data = None
    with pytest.raises(ValueError, match="^cannot verify cart recovery history$"):
        cart_hint_recovery.audit(data)


def test_no_clock_or_relative_bounds_do_not_establish_an_identical_completed_window():
    first, _ = pair_pages()
    args, body = first
    no_clock = "\n".join(s for s in body.splitlines() if not s.startswith("- Query executed at: "))
    assert no_clock != body and cart_hint_recovery._clock(args, no_clock) is None
    for key, value in (("start_time", "-3600"), ("end_time", "-60")):
        assert cart_hint_recovery._clock({**args, key: value}, body.replace(args[key], value)) is None


def test_export_counts_pages_separately_from_requests_and_leaves_exact_counters_alone(tmp_path, capsys):
    from scripts import cart_hint_followup as cli
    from scripts import trajectory_cost

    first = sample(available=2, removed=2, limit=4)
    a, b = first[1].splitlines()[:2]
    second = _open(_error(), a, _error(**{REQ: "synthetic-1"}), b, limit=4)
    data = _archive(first, second)
    path = tmp_path / trajectory_cost.FILES[0]
    path.write_text(json.dumps(data), encoding="utf8")
    before = cli.report(archive=path)
    out = tmp_path / "report.json"
    assert cli.main(["--archive", str(path), "--out", str(out), "--recovery"]) == 0
    text = out.read_text(encoding="utf8")
    result = json.loads(text)
    assert json.loads(capsys.readouterr().out) == {"source": "archive", **result["summary"]}
    assert result["summary"].pop("recovery") == {
        "requests": 2,
        "by_state": {"recovered": 2},
        "recovered_requests": 2,
        "recovered_pages": 1,
        "recovered_runs": 1,
        "by_method": {"open": 2},
        "by_rpc": {"shippingservice.GetQuote": 2},
    }
    assert result["summary"]["ping_matches"] == {"no_exact_request": 1}
    assert result["checks"][0].pop("requests") == _audit(data)
    assert result == before
    for forbidden in (
        PRIVATE,
        POD,
        "synthetic-",
        "tool_call_id",
        "http.req",
        "exclude_filter",
        "2026-",
        "rpc error",
    ):
        assert forbidden not in text
    with pytest.raises(ValueError):
        cli.report(archive=path, recovery=1)


def test_existing_or_pending_evidence_is_not_counted_as_first_recovery(tmp_path):
    from scripts import cart_hint_followup as cli
    from scripts import trajectory_cost

    data = tagged(*pair_pages())
    _parallel(data, 0, reverse=True)
    path = tmp_path / trajectory_cost.FILES[0]
    path.write_text(json.dumps(data), encoding="utf8")
    result = cli.report(archive=path, recovery=True)["summary"]["recovery"]
    assert result["requests"] == 1 and result["by_state"] == {"already_visible": 1}
    assert result["recovered_pages"] == result["recovered_runs"] == result["recovered_requests"] == 0
    assert result["by_rpc"] == result["by_method"] == {}
