"""Only a completed, visible prefix can support a latency scope reminder."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_cart_request_review import messages
from test_decision_scope import _card
from test_visible_failures import CODE, METHOD, REQ, STAMP

from triage import (
    incident_scope,
    monitor_log_scope,
    remediate,
    symptom_scope,
    traffic_scope,
)


def _case(*pages, revision=None, **changes):
    stats = {
        "seconds": 150,
        "requests": 30,
        "slow_180ms": 14,
        "p50_ms": 101,
        "p90_ms": 502,
        "p99_ms": 899,
        "http_500": 3,
        "checkout_p50_ms": 482,
        "checkout_attempts": 8,
        "checkout_failed": 2,
        "card_rejected": 2,
        **changes,
    }
    if revision:
        stats["summary_revision"] = revision
    if revision == traffic_scope.SUMMARY_REVISION:
        stats["seconds_basis"] = traffic_scope.ELAPSED
    stats["share_slow"] = stats["slow_180ms"] / stats["requests"]
    text = (
        "用户反馈：下单变慢，没有报错。\n"
        + symptom_scope.MARKER
        + remediate.describe(stats, checkout=True)
    )
    return [{"role": "user", "content": text}, *messages(*(pages or [_page(*_card())]))]


def _review(history, **kwargs):
    before = deepcopy(history)
    result = incident_scope.review(history, **kwargs)
    assert history == before
    for token in (
        "private",
        STAMP,
        REQ,
        "visa_electron",
        "rpc error",
        "pod_name",
        "tool_call_id",
    ):
        assert token not in repr(result)
    return result


@pytest.mark.parametrize("revision", [None, *traffic_scope.HTTP_SUMMARIES])
@pytest.mark.parametrize("cards", [1, 2, 3])
def test_counts_and_repeated_examples_do_not_require_a_specific_incident_or_report(
    revision, cards
):
    page = _page("private", *_card(), *_card("private-other"), omitted=4)
    history = _case(
        page,
        page,
        revision=revision,
        http_500=cards,
        checkout_failed=cards,
        card_rejected=cards,
    )
    history[1]["content"] = "private"
    note = _review(history)
    assert note["through_turn"] == 2 and note["measurement"]["card_refusals"] == cards
    src = note["source"]
    assert src["issued"] == src["returned"] == 1 and src["visible_from"] == 2
    assert (
        src["error_line"] == 2
        and src["completion_lines"] == [3]
        and src["omitted"] == 4
    )
    text = note["advice"]
    assert (
        f"至少 {14 - cards} 个未返回 5xx" in text
        and f"至少 {4 - cards} 笔下单慢" in text
    )
    assert "不能相加" in text and "第 2、3 行" in text and "未证实" in text
    assert "explanation" in text and "独立根因" in text and "不能断言影响为零" in text
    assert "支付服务" in text and "共享资源排队" in text


def test_only_proven_bounds_are_reported_even_with_estimated_refusal_count():
    history = _case(
        revision=traffic_scope.SUMMARY_REVISION,
        http_500=14,
        checkout_p50_ms=101,
        legacy_card_rejected=2,
    )
    note = _review(history)
    assert note["measurement"]["slow_without_http_5xx_min"] == 0
    assert "至少 12 个不属于下单失败" in note["advice"]
    assert "笔下单慢" not in note["advice"] and "不能相加" not in note["advice"]


@pytest.mark.parametrize("slow", [0, 2])
def test_no_notice_when_failures_could_cover_every_slow_request(slow):
    history = _case(
        slow_180ms=slow, p90_ms=120, p99_ms=899 if slow else 130, checkout_p50_ms=12
    )
    assert monitor_log_scope._summary(history)["slow"] == slow
    assert _review(history) is None


@pytest.mark.parametrize("compacted", [True, None, 0, "false"])
def test_caller_must_supply_an_uncompacted_prefix(compacted):
    assert _review(_case(), compacted=compacted) is None


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("conflict", [True, False])
def test_wait_for_every_parallel_reply_and_map_source_by_issue_order(reverse, conflict):
    _, done = _card()
    other = {**done, CODE: 200, REQ: done[REQ] if conflict else "other"}
    user, first, a, second, b = _case(_page(*_card()), _page(other))
    first["tool_calls"].extend(second["tool_calls"])
    history = [user, first, *([b, a] if reverse else [a, b])]
    for i in range(len(history)):
        assert _review(history[:i]) is None
    note = _review(history)
    if conflict:
        assert note is None
    else:
        assert note["source"]["issued"] == 1 and note["source"]["returned"] == 1 + int(
            reverse
        )
        assert f"第 {1 + int(reverse)} 个回包" in note["advice"]


def test_later_conflict_retracts_only_the_current_snapshot():
    error, done = _card()
    history = _case(_page(error, done), _page({**done, CODE: 200}))
    previous = _review(history[:3])
    assert previous["through_turn"] == 1
    assert _review(history) is None and _review(history[:3]) == previous


@pytest.mark.parametrize(
    "fault", ["order", "other_id", "other_session", "method", "code", "split", "reason"]
)
def test_require_an_ordered_same_request_refusal_and_completion_on_one_page(fault):
    error, done = _card()
    if fault == "other_id":
        error[REQ] = "private-other"
    elif fault == "other_session":
        error["session"] = "private-other"
    elif fault == "method":
        error[METHOD] = done[METHOD] = "GET"
    elif fault == "code":
        done[CODE] = 503
    elif fault == "reason":
        error["error"] = "private " + error["error"]
    pages = [_page(done, error)] if fault == "order" else [_page(error, done)]
    if fault == "split":
        pages = [_page(error), _page(done)]
    assert _review(_case(*pages)) is None


@pytest.mark.parametrize(
    "fault",
    [
        "complaint",
        "duplicate",
        "changed",
        "missing",
        "ranks",
        "counts",
        "echo",
        "paused",
        "error",
        "answer",
    ],
)
def test_ignore_changed_complaints_invalid_measurements_and_unverified_replies(fault):
    history = _case()
    user, request, reply = history
    if fault == "complaint":
        user["content"] = user["content"].replace("没有报错", "有用户付款失败")
    elif fault == "duplicate":
        user["content"] += "\n" + user["content"].splitlines()[1]
    elif fault == "changed":
        history.insert(1, {"role": "user", "content": "private"})
    elif fault == "missing":
        history = _case(card_rejected=0)
    elif fault == "ranks":
        history = _case(p50_ms=600)
    elif fault == "counts":
        history = _case(card_rejected=3)
    elif fault == "echo":
        reply["content"] = reply["content"].replace("boutique", "private", 1)
    elif fault == "paused":
        request["pending_approval"] = False
    elif fault == "error":
        reply["status"] = "error"
    elif fault == "answer":
        history.append({"role": "assistant", "content": "private"})
    assert _review(history) is None


def test_inspect_distinguishes_a_withdrawn_notice_from_an_incomplete_batch():
    error, done = _card()
    history = _case(_page(error, done), _page({**done, CODE: 200}))
    before = deepcopy(history)
    note = incident_scope.inspect(history[:3])
    assert note["state"] == "check_scope" and note == _review(history[:3])
    assert (
        incident_scope.inspect(tuple(history[:3]))
        == _review(tuple(history[:3]))
        == note
    )
    assert incident_scope.inspect(history[:-1]) == {"version": 1, "state": "invalid"}
    assert incident_scope.inspect(history) == {
        "version": 1,
        "state": "no_notice",
        "through_turn": 2,
    }
    assert history == before


def test_observer_requires_the_original_uncompressed_prefix_and_rechecks_conflicts():
    from test_decision_correction import _feed
    from test_decision_observer import _new

    error, done = _card()
    history = _case(_page(error, done), _page({**done, CODE: 200}))
    prefix = history[:3]
    guard = _new()
    assert guard.incident_scope(prefix, compacted=False) is None
    assert not _feed(guard, prefix[:1], prefix[1])[0]
    latest = deepcopy(guard.latest)
    note = guard.incident_scope(prefix, compacted=False)
    assert note == _review(prefix)
    note["source"].clear()
    assert guard.incident_scope(prefix, compacted=False) == _review(prefix)
    assert guard.latest == latest
    for flag in (True, None, 0):
        assert guard.incident_scope(prefix, compacted=flag) is None
    # Both altered prefixes independently support a notice. Neither is the
    # exact input and tool batch previously observed by this host.
    edited = deepcopy(prefix)
    edited[0] = _case(card_rejected=1)[0]
    assert _review(edited) and guard.incident_scope(edited, compacted=False) is None
    edited = deepcopy(prefix)
    edited[1]["content"] = "private"
    assert _review(edited) and guard.incident_scope(edited, compacted=False) is None
    assert not _feed(guard, prefix, history[3])[0]
    assert guard.incident_scope(history, compacted=False) is None
    assert guard.active and "private" not in repr(vars(guard))


def test_observer_waits_for_siblings_and_stops_at_the_next_choice():
    from test_cart_stream import _plain
    from test_decision_correction import _feed
    from test_decision_observer import _inspect, _new

    user, first, a, second, b, third, _ = _case(
        _page(*_card()), _page(*_card("other")), _page(*_card("next"))
    )
    first["tool_calls"].extend(second["tool_calls"])
    history = [user, first, a, b]
    guard = _new()
    assert not _feed(guard, [user], first)[0]
    assert guard.incident_scope(history[:-1], compacted=False) is None
    assert incident_scope.inspect(history[:-1])["state"] == "invalid"
    assert guard.incident_scope(history, compacted=False) == _review(history)
    _inspect(guard, _plain(third))
    assert guard.incident_scope(history, compacted=False) is None


def test_wire_records_are_independent_even_when_request_ids_repeat():
    import io
    import json

    from scripts import decision_stream

    positive = _case()
    unrelated = _case(_page(_card()[1]))
    other = _case(card_rejected=1, http_500=1, checkout_failed=1)
    histories = [positive, unrelated, positive[:-1], other]
    lines = [json.dumps(h, ensure_ascii=False).encode() + b"\n" for h in histories]
    lines.insert(3, b"[bad]\n")
    output = io.BytesIO()
    assert (
        decision_stream.serve(
            io.BytesIO(b"".join(lines)),
            output,
            incident_scope=True,
            limit=max(map(len, lines)),
        )
        == 0
    )
    packets = [json.loads(line) for line in output.getvalue().splitlines()]
    invalid = {"version": 1, "state": "invalid"}
    quiet = {"version": 1, "state": "no_notice", "through_turn": 1}
    expected = [_review(positive), quiet, invalid, invalid, _review(other)]
    assert packets == [
        {"sequence": i, "review": result} for i, result in enumerate(expected, 1)
    ]


@pytest.mark.parametrize(
    "mode",
    [
        "monitor_scope",
        "population_scope",
        "address_states",
        "paired_issues",
        "log_selection",
    ],
)
def test_incident_scope_cannot_share_another_wire_mode(mode):
    import io

    from scripts import decision_stream

    with pytest.raises(ValueError, match="incompatible prefix formats"):
        decision_stream.serve(
            io.BytesIO(), io.BytesIO(), limit=1, incident_scope=True, **{mode: True}
        )
