"""The compact receipt must preserve controls, evidence and exact member positions."""

from copy import deepcopy

import pytest
import test_quote_probe_dispatch as harness
from test_quote_batch_trial import panels

from scripts import quote_grouped_trial as lab

logs = harness.logs


def test_same_pinned_request_parameters_and_labeled_outcomes(logs):
    api, runner = harness.boundary()
    groups = panels()
    before = deepcopy(groups)
    report = lab.measure(api, logs, groups)
    assert groups == before
    assert runner.reads[::2] == runner.reads[1::2]
    assert report["dispatches"] == {"frontend": 18, "probes": 18}
    totals = report["totals"]
    assert totals["requests"] == 162 and totals["unique_records"] == 30
    assert totals["reports"] == 45 and totals["confirmed"] == 24 and totals["corrected"] == 21
    assert [p["unique_records"] for p in report["pages"]] == [1, 2, 7] * 3
    assert totals["grouped_bytes"] < totals["plain_bytes"] // 2
    assert report["peak_bytes"]["grouped_bytes"] < 4096 < report["peak_bytes"]["plain_bytes"]


def test_distinct_member_reference_even_when_several_requests_share_a_witness(logs):
    group = panels()[-1]
    session = lab.quote_probe_dispatch.BatchSession(harness.boundary()[0], logs, group["lines"])
    first, _, _, _, mapping, checks, _, _ = lab._dispatch(session, lab.quote_batch_trial._reader(group), True)
    assert "example-2" in first[1]["content"]
    assert mapping["example-2"] == (2, 6)
    check = next(c for c in checks if c.claim == "registered")
    assert check.refuted == 11
    assert "第 3、4 行对应补查 #2 第 2 组第 6 笔。" in check.replacement
    assert "paymentservice" in check.replacement and "example-" not in check.replacement


@pytest.mark.parametrize("wrong", ["omitted", "extra", "duplicate", "source", "tap", "fold", "shape"])
def test_no_preview_on_invalid_groups(logs, wrong):
    group = panels()[2]
    session = lab.quote_probe_dispatch.BatchSession(harness.boundary()[0], logs, group["lines"])
    session.frontend()
    ids = [f"example-{n + 1}" for n in range(8)]
    reader = lab.quote_batch_trial._reader(group)
    plain = reader(ids)
    packed = lab.quote_grouped.pack(ids, plain)
    rows = packed["rows"]
    if wrong == "omitted":
        rows[0]["requests"].pop()
    if wrong == "extra":
        rows[0]["requests"].append("not-in-query")
    if wrong == "duplicate":
        rows[0]["requests"][0] = rows[-1]["requests"][0]
    if wrong == "source":
        rows[1]["bound"] = False
    if wrong == "tap":
        rows[-1]["tap"] = True
    if wrong == "fold":
        extra = deepcopy(rows[0])
        extra["requests"] = [rows[0]["requests"].pop()]
        rows.append(extra)
    if wrong == "shape":
        packed = plain
    block = lab.quote_report_trial._report(8, "registered")
    args = (block, session.messages, ((tuple(ids), packed),))
    assert lab.quote_statement.inspect(*args, grouped=True) is None
    assert lab.quote_statement.preview(*args, grouped=True) is None
    assert lab.quote_statement.preview(*args, grouped=1) is None
