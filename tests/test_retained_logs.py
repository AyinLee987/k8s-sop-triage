"""Synthetic Holmes pages only. The handoff decides eligibility before extraction."""

from collections import Counter
from copy import deepcopy

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record
from test_log_stages import page as empty

from scripts import log_second_page_replay as old
from triage import (
    grading_feedback,
    log_handoff,
    log_investigation,
    log_preview,
    retained_logs,
)


def test_metadata_stays_in_visible_order_but_body_lookup_uses_archive_call_number():
    short = page(limit=1)
    full = page(limit=32)
    raw = record(("success", short), ("no_data", empty()), ("success", page(limit=3)), ("success", full))
    raw["tool_calls"].reverse()
    raw["tool_calls"][1]["result"]["data"] = "not the visible result"
    before = deepcopy(raw)
    report = log_handoff.inspect(raw)["rows"]
    assert [r["state"] for r in report] == ["omitted", "empty", "unverified", "displayed"]

    counts = Counter()
    stream = retained_logs.pages(raw, counts)
    assert iter(stream) is stream and not counts
    observations = list(stream)
    assert raw == before
    assert [row for row, _ in observations] == [report[0], report[3]]
    assert [row["call"] for row, _ in observations] == [4, 1]
    assert [row["visible_from"] for row, _ in observations] == [2, 5]
    bodies = [body for _, body in observations]
    assert bodies == [log_preview.split_output(p[1])[0] for p in (short, full)]
    assert counts == {"calls": 4, "nonempty": 2, "retained": 2}
    # A one-line page keeps its place even when no expansion can be requested for it.
    (choice,) = log_investigation.candidates(bodies, 5, byte_cap=4096)
    assert choice.index == 1
    legacy = Counter()
    assert list(old._pages(raw, legacy)) == [(row["state"], body) for row, body in observations]
    assert legacy == counts


def test_mixed_container_and_bad_rows_cannot_displace_the_next_usable_page():
    args, text = page(limit=3)
    mixed = text.replace("Total logs found", "- Container(s): Multiple containers\nTotal logs found")
    blank = text.splitlines()[0] + "\n  \n" + text.split("\n", 2)[2]
    raw = record(*(("success", (args, s)) for s in (mixed, blank, text.replace("\n", "\r\n"))))
    counts = Counter()
    ((row, body),) = retained_logs.pages(raw, counts)
    assert row == log_handoff.inspect(raw)["rows"][2]
    assert body == log_preview.split_output(text)[0]
    assert counts == {"calls": 3, "nonempty": 3, "multi": 1, "unsupported": 1, "retained": 1}


@pytest.mark.parametrize("key", sorted(grading_feedback.FIELDS))
def test_presence_of_feedback_even_with_a_null_value_rejects_the_whole_record(key, monkeypatch):
    raw = record(("success", page()))
    raw[key] = None
    monkeypatch.setattr(old.log_handoff, "inspect", lambda _: pytest.fail("unexpected inspection"))
    for read in (retained_logs.pages, old._pages):
        with pytest.raises(ValueError, match="invalid retained log experiment"):
            list(read(raw, Counter()))


@pytest.mark.parametrize("fault", ["compacted", "missing", "duplicate", "bad_turn_count"])
def test_an_unverified_history_fails_without_partial_results(fault):
    raw = record(("success", page()), ("success", page()))
    if fault == "compacted":
        raw["num_compactions"] = 1
    elif fault == "missing":
        raw["messages"].pop(1)
    elif fault == "duplicate":
        raw["messages"].insert(2, deepcopy(raw["messages"][1]))
    else:
        raw["num_llm_calls"] = 99
    counts = Counter()
    with pytest.raises(ValueError):
        list(retained_logs.pages(raw, counts))
    assert not counts


@pytest.mark.parametrize("fault", ["footer", "clip", "shown", "bytes", "lines"])
def test_existing_module_hooks_and_local_bounds_remain_effective(monkeypatch, fault):
    raw = record(("success", page(limit=3)))
    report = log_handoff.inspect(raw)
    monkeypatch.setattr(old.log_handoff, "inspect", lambda _: report)
    saved = raw["tool_calls"][0]["result"]
    if fault == "footer":
        saved["data"] = "not a page"
    elif fault == "clip":
        saved["data"] = log_preview.TRUNCATION_PREFIX + "\n" + saved["data"].split("\n", 1)[1]
    elif fault == "shown":
        report["rows"][0]["shown"] += 1
    elif fault == "bytes":
        monkeypatch.setattr(old.log_second_page, "MAX_BYTES", 1)
    else:
        monkeypatch.setattr(old.log_second_page, "MAX_LINES", 2)
    category = "unsupported" if fault in ("bytes", "lines") else "unaligned"
    for read in (retained_logs.pages, old._pages):
        counts = Counter()
        assert list(read(raw, counts)) == []
        assert counts == {"calls": 1, "nonempty": 1, category: 1}


@pytest.mark.parametrize("call", [True, 0, -1, 2, 1.0])
def test_invalid_archive_coordinate_never_wraps_around(monkeypatch, call):
    raw = record(("success", page()))
    report = log_handoff.inspect(raw)
    report["rows"][0]["call"] = call
    monkeypatch.setattr(log_handoff, "inspect", lambda _: report)
    with pytest.raises(ValueError):
        list(retained_logs.pages(raw, Counter()))
