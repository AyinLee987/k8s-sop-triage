"""Observe only new log evidence, before releasing the next synthetic choice."""

from copy import deepcopy

import pytest
from test_decision_log_time import _time
from test_drift_after_time import _open, _source
from test_drift_endpoint_followup import _both, _drive
from test_drift_prefix_logs import _later
from test_drift_verified_prompt import _boundaries, _tails
from test_endpoint_query import ADDRESS, OK, query
from test_log_arguments import FIXED, SECRET
from test_tool_localization_query import _raw

from scripts import drift_prompt_replay as lab
from triage import decision_drift, drift_prompt


def _read(o, h, *, budget=1024, enabled=True, endpoint=False):
    saved = deepcopy((o.current, o.first_verified, h))
    copy = o.next_verified_input(
        h, compacted=False, max_added_bytes=budget, log_followup=enabled, endpoint_followup=endpoint
    )
    assert saved == (o.current, o.first_verified, h)
    return copy


def _pages(o, h):
    report = o.first_log_followup(h, compacted=False)
    assert report["through_turn"] == o.observed
    return report["pages"]


@pytest.mark.parametrize("reverse", [False, True])
def test_tied_receipts_and_sources_each_add_a_single_note_per_reply(reverse):
    drive = _drive([_source(None), _time()], [_later(), _later()], reverse=reverse)
    o, h, old = next(drive)
    assert _pages(o, h) == [] and old == _read(o, h)
    o, h, old = next(drive)
    assert old is None
    assert _read(o, h[:-1]) is None and o.first_log_followup(h[:-1], compacted=False) is None
    pages = _pages(o, h)
    assert [(p["prior_issued"], p["issued"]) for p in pages] == [(1, 3), (1, 4), (2, 3), (2, 4)]
    pages[0]["issued"] = 99
    o.first_verified[0]["turn"] = 999
    o.current.clear()
    copy = _read(o, h)
    notes = _tails(h, copy)
    assert len(notes) == 2
    for note in notes:
        assert "#1 时间参数报错" in note and "#2 时间参数报错" in note
        assert note.count(drift_prompt._VERIFIED) == note.count("展示 1/1 行") == 1
        assert all(token not in note for token in ("#99", FIXED["pod_name"], SECRET, "other text", "2025-"))
    size = sum(len(text.encode()) for text in notes)
    assert _read(o, h, budget=size) == copy
    assert _read(o, h, budget=size - 1) is None
    assert _read(o, h, enabled=1) is None
    assert _read(o, copy) is None


def test_a_miss_and_a_later_first_hit_have_separate_boundaries():
    first = _later(filter=None)
    first["result"]["data"] = first["result"]["data"].replace("other text", "different")
    h = _raw([_source("other text")], [first], [_open()], [_later()])["messages"]
    report = decision_drift.locate(h, compacted=False)
    plan = lab._plan(report, verified=True)
    lab._include_logs(plan, h, report)
    numbers = {r["id"]: i for i, r in enumerate((r for m in h for r in m.get("tool_calls") or ()), 1)}
    assert sorted(plan) == [2, 3, 4]
    for t, (actor, rows, old) in enumerate(_boundaries(h), 2):
        copy = _read(actor, rows)
        lab._verify_input(rows, copy or rows, numbers, plan.get(t, {}))
        if t in (3, 4):
            with pytest.raises(ValueError):
                lab._verify_input(rows, rows, numbers, plan[t])
            seen = _tails(rows, copy)[0]
            assert f"{t - 3} 行符合原文字条件" in seen and "无法确认时间覆盖" in seen
        else:
            assert old == copy


def test_tied_endpoint_and_time_origins_do_not_overwrite_each_other():
    drive = _drive([_both(), _time()], [query(ADDRESS, OK), _later(), _time()])
    next(drive)
    o, h, old = next(drive)
    assert old is not None
    combined = _read(o, h, endpoint=True)
    notes = _tails(h, combined)
    assert len(notes) == 3
    assert sum("端口号" in n for n in notes) == sum("同名 Pod" in n for n in notes) == 1
    assert _read(o, h, budget=sum(len(n.encode()) for n in notes) - 1, endpoint=True) == old


@pytest.mark.parametrize(
    "damage", ["source", "echo", "id", "marker", "count", "foreign", "boundary", "pending"]
)
def test_no_changed_input_on_bad_boundary(damage):
    drive = _drive([_time()], [_later()])
    next(drive)
    o, h, _ = next(drive)
    assert _read(o, h)
    if damage == "source":
        h[-3]["content"] += " "
    elif damage == "echo":
        h[-1]["content"] = h[-1]["content"].replace(FIXED["pod_name"], "elsewhere", 1)
    elif damage == "id":
        h[-1]["tool_call_id"] = "bad"
    elif damage == "marker":
        h[-1]["content"] += drift_prompt._VERIFIED
    elif damage == "count":
        h[-1]["token_count"] = True
    elif damage == "foreign":
        h[-1]["extra"] = "untrusted"
    elif damage == "boundary":
        h.append({"role": "user", "content": "other"})
    else:
        h.pop()
    assert _read(o, h) is None


def test_unrelated_first_error_and_in_flight_calls_cannot_start_a_new_note():
    for batches in ([[_both()], [_time()], [_later()]], [[_time(), _later()]]):
        for actor, h, old in _drive(*batches):
            assert not _pages(actor, h)
            assert _read(actor, h) == old
