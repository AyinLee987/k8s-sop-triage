"""Only the first supported observation, without using any investigation or grader."""

from copy import deepcopy

import pytest
from test_cart_reply_guards import _page
from test_decision_log_time import _time
from test_decision_scope import _card
from test_drift_verified_prompt import _boundaries, _tails
from test_incident_scope import _case
from test_log_funnel import STAMP as CLOCK
from test_log_funnel import page
from test_tool_localization_query import _raw
from test_trajectory_cost import result
from test_visible_failures import CODE, REQ

from scripts import drift_prompt_replay as lab
from triage import decision_drift, drift_prompt, incident_scope


def _log(*lines):
    params, text = _page(*lines)
    return result(params=params, body="\n" + text)


def _history(*batches, **stats):
    raw = _raw(*batches)["messages"]
    i = next(i for i, row in enumerate(raw) if row["role"] == "assistant")
    return [_case(**stats)[0], *raw[i:]]


def _read(actor, h, *, limit=1024, enabled=True, compacted=False, log=False):
    original = deepcopy((actor.current, actor.first_verified, h))
    result = actor.next_verified_input(
        h, compacted=compacted, max_added_bytes=limit, symptom_scope=enabled, log_followup=log
    )
    assert original == (actor.current, actor.first_verified, h)
    return result


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("duplicate", [False, True])
def test_first_example_uses_issue_order_once_and_never_becomes_a_tool_error(reverse, duplicate):
    card = _card()
    other = card if duplicate else _card("private-other")
    rows = _history([_log("blank")], [_log("one", *card), _log(*other)], [_log(*card)])
    if reverse:
        rows[4:6] = rows[4:6][::-1]
    assert incident_scope.review(rows[:-1])
    drive = _boundaries(rows)
    actor, h, old = next(drive)
    assert not old and _read(actor, h) is None
    actor, h, old = next(drive)
    assert not old and not actor.first_verified
    assert _read(actor, h[:-1]) is None and _read(actor, h, compacted=True) is None
    assert _read(actor, h, enabled=1) is None
    copy = _read(actor, h)
    [note] = _tails(h, copy)
    assert "#2" in note and "第 2、3 行" in note and "至少 2 笔慢下单未计为失败" in note
    assert all(k not in note for k in ("private", "rpc error", "visa_electron", drift_prompt._VERIFIED))
    assert "同一笔" in note and "未逐笔" in note and "支付链路" in note
    pos = next(i for i, m in enumerate(h) if m.get("tool_call_id") == h[3]["tool_calls"][0]["id"])
    assert copy[pos] != h[pos]
    assert _read(actor, copy) is None
    assert _read(actor, h, limit=len(note.encode())) == copy
    assert _read(actor, h, limit=len(note.encode()) - 1) is None
    assert _read(*next(drive)[:2]) is None


@pytest.mark.parametrize("fault", ["id", "session", "status", "order", "split", "conflict", "bounds"])
def test_one_changed_fact_suppresses_the_note(fault):
    e, d = _card()
    stats = {}
    if fault == "id":
        e[REQ] = "private-other"
    if fault == "session":
        e["session"] = "private-other"
    if fault == "status":
        d[CODE] = 200
    if fault == "bounds":
        stats.update(http_500=14, checkout_p50_ms=101, legacy_card_rejected=2)
    batches = [[_log(d, e) if fault == "order" else _log(e, d)]]
    if fault == "split":
        batches = [[_log(e)], [_log(d)]]
    if fault == "conflict":
        batches[0].append(_log({**d, CODE: 200}))
    for actor, h, old in _boundaries(_history(*batches, **stats)):
        assert _read(actor, h) == old is None


@pytest.mark.parametrize("gap", [False, True])
def test_later_start_invalidating_old_example_does_not_rearm_the_reminder(gap):
    e, d = _card()
    started = {**e, "message": "request started", "timestamp": d["timestamp"]}
    batches = [[_log(started)], [_log(*_card("other"))]] if gap else [[_log(started, *_card("other"))]]
    rows = _history([_log(e, d)], *batches)
    drive = _boundaries(rows)
    actor, h, _ = next(drive)
    assert _read(actor, h)
    if gap:
        actor, h, _ = next(drive)
        assert incident_scope.review(h) is None and not _read(actor, h)
    actor, h, _ = next(drive)
    assert incident_scope.review(h)["source"]["issued"] == 2 + gap
    assert _read(actor, h) is None


def _filtered(include, exclude=None):
    params, template = page(
        total=2, matched=2, excluded=0, available=2, include=include, exclude=exclude, limit=2, window=False
    )
    footer = template.split("\n", 2)[2].replace(CLOCK, "2026-01-02T14:02:00Z")
    text = _page(*_card())[1].split("\n", 2)[:2]
    return result(params=params, body="\n" + "\n".join([*text, footer]))


@pytest.mark.parametrize(
    "include,exclude,ordinary_first",
    [
        ("visa_electron", None, False),
        ("request", "error", False),
        ('"absent":|visa_electron', None, False),
        # The optional prompt only accepts the smaller literal-only filter set.
        ("request.*", None, True),
    ],
)
def test_bad_text_condition_cannot_own_first_or_suppress_later_valid_page(include, exclude, ordinary_first):
    rows = _history([_filtered(include, exclude)], [_filtered('"message":')])
    drive = _boundaries(rows)
    actor, h, _ = next(drive)
    assert bool(incident_scope.review(h)) is ordinary_first
    assert incident_scope.review(h, verify_rows=True) is None
    assert _read(actor, h) is None
    actor, h, _ = next(drive)
    current = incident_scope.review(h)
    assert current and current["source"]["issued"] == (1 if ordinary_first else 2)
    assert incident_scope.review(h, verify_rows=True)["source"]["issued"] == 2
    [note] = _tails(h, _read(actor, h))
    assert "#2" in note
    plan = {}
    lab._include_scope(plan, rows)
    assert list(plan) == [3] and list(plan[3]) == [2]


def test_doubled_tool_receipt_is_not_two_notes_on_one_reply():
    rows = _history([_log(*_card())])
    actor, h, _ = next(_boundaries(rows))
    copy = _read(actor, h)
    plan = {}
    lab._include_scope(plan, rows)
    with pytest.raises(ValueError):
        lab._verify_input(h + [h[-1]], copy + [copy[-1]], {h[-1]["tool_call_id"]: 1}, plan[2])


def test_same_reply_can_show_log_and_scope_evidence_without_displacing_either():
    entry = _log(*_card())
    params = {**entry["result"]["params"], "start_time": "null"}
    rows = _history([_time(params)], [entry])
    # Leave the observer at the actual pre-completion boundary.
    drive = _boundaries(rows)
    next(drive)
    actor, h, old = next(drive)
    assert not old and incident_scope.review(h)
    log = _read(actor, h, log=True, enabled=False)
    scope = _read(actor, h)
    combined = _read(actor, h, log=True)
    [a], [b], [both] = [_tails(h, x) for x in (log, scope, combined)]
    assert both == a + b and "时间参数" in a and "拒卡" in b
    assert _read(actor, h, log=True, limit=len(both.encode()) - 1) == log
    report = decision_drift.locate(rows, compacted=False)
    plan = lab._plan(report, verified=True)
    lab._include_logs(plan, rows, report)
    lab._include_scope(plan, rows)
    numbers = {m["tool_call_id"]: i for i, m in enumerate((m for m in h if m["role"] == "tool"), 1)}
    checks = lab._verify_input(h, combined, numbers, plan[3])
    assert [v["kind"] for v in checks] == ["log_followup", "symptom_scope"]
    for wrong in (log, scope, h):
        with pytest.raises(ValueError):
            lab._verify_input(h, wrong, numbers, plan[3])

@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("strict", [False, True])
def test_same_request_can_reappear_in_a_valid_parallel_reply(reverse, strict):
    user, first, x, y, _ = _history([_filtered("visa_electron"), _filtered('"message":')])
    replies = {r["tool_call_id"]: r for r in (x, y)}
    a, b = [replies[req["id"]] for req in first["tool_calls"]]
    history = [user, first, *([b, a] if reverse else [a, b])]
    assert incident_scope.review(history[:-1], verify_rows=strict) is None
    source = incident_scope.review(history, verify_rows=strict)["source"]
    assert source["issued"] == 2 and source["returned"] == (1 if reverse else 2)
    assert source["visible_from"] == 2


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("strict", [False, True])
def test_rejecting_a_filter_cannot_hide_contradictions(reverse, strict):
    bad = _filtered("visa_electron")
    key = '"http.resp.status": 500'
    assert key in bad["result"]["data"]
    bad["result"]["data"] = bad["result"]["data"].replace(key, '"http.resp.status": 200')
    good = _filtered('"message":')
    rows = _history([good], [bad]) if reverse else _history([bad], [good])
    assert incident_scope.review(_history([good])[:-1], verify_rows=strict)
    assert incident_scope.review(rows[:-1], verify_rows=strict) is None
