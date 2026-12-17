"""Render grouped EndpointSlice checks inside the existing private tool review only."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import UUID

import pytest
from test_endpoint_query import ADDRESS, BAD_IP, IP, ITERATE, OK, query
from test_endpoint_retry import BOTH, FINAL, PARTIAL, PORTS
from test_query_visibility import PRIVATE
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET
from test_trajectory_draft import load, save

from scripts import trajectory_review as review
from triage import endpoint_groups


def test_grouped_notes_are_optional_and_local(tmp_path, monkeypatch):
    raw = _raw([query(BOTH, err=BAD_IP)], [query(PARTIAL, err=ITERATE)], [query(FINAL, PORTS)])
    src = save(tmp_path / "trace.json", raw)
    ticket = UUID(int=539)
    monkeypatch.setattr(review, "uuid", SimpleNamespace(uuid4=lambda: ticket))
    old, new = tmp_path / "old", tmp_path / "new"
    baseline = review.prepare(src, old)
    assert review.main([str(src), "--out", str(new), "--tool-checks", "--query-arguments"]) == 0
    assert load(src) == raw
    local = new / "local"
    summary = load(local / "summary.json")
    assert summary == {**baseline, "tool_checks_notes": 1, "endpoint_groups_notes": 1}
    for fixed in (
        "local/index.json",
        f"packets/{ticket.hex}.json",
        f"local/{ticket.hex}/baseline.json",
        f"local/{ticket.hex}/candidate.json",
    ):
        assert (old / fixed).read_bytes() == (new / fixed).read_bytes()
    assert not list(old.rglob("endpoint_groups.*"))
    for p in new.rglob("endpoint_groups.*"):
        assert p.is_relative_to(local)
    doc = (local / "endpoint_groups.md").read_text(encoding="utf8")
    assert f"[trace.json]({ticket.hex}/review.md)" in doc
    assert doc.count("回包 #3") == 1 and "**#1、#2**" in doc and "仍缺地址" in doc
    grouped = load(local / ticket.hex / "endpoint_groups.json")
    requested = grouped["requested"]
    assert {k: v for k, v in grouped.items() if k != "requested"} == endpoint_groups.inspect(raw)
    assert requested == endpoint_groups.inspect(raw, detailed=True)["groups"]
    assert [r["targets"] for r in requested] == [["addresses", "port_record"], ["addresses", "port_number"]]
    assert "原始端口对象" in doc and "端口号" in doc
    report = (local / ticket.hex / "review.md").read_text(encoding="utf8")
    assert report.count(endpoint_groups.markdown(grouped)) == 1
    for marker in (PRIVATE, SECRET, "jq_expr", "tool_call_id", "boutique", ".items", "8080", "Cannot iterate"):
        assert marker not in doc


@pytest.mark.parametrize("raw", [_raw([query(ADDRESS, OK)]), {"record_only": True}])
def test_no_empty_private_section(tmp_path, raw):
    output = tmp_path / "batch"
    summary = review.prepare(save(tmp_path / "trace.json", raw), output, tool_checks=True)
    assert "endpoint_groups_notes" not in summary
    assert not list(output.rglob("endpoint_groups.*"))


def test_distinct_pages_and_mixed_timing_are_explicit():
    raw = _raw(
        [query(BOTH, err=BAD_IP)],
        [query(BOTH, err=BAD_IP), query(ADDRESS, OK)],
        [query(FINAL, PORTS)],
        [query(BOTH, err=BAD_IP)],
    )
    view = endpoint_groups.inspect(raw)
    before = deepcopy(view)
    text = endpoint_groups.markdown(view)
    assert view == before
    assert "不能拼接" in text and "先看 #" not in text
    assert "与 #2 的报错同轮看到" in text and "在 #4 的报错之前已看到" not in text
    assert "在 #5 的报错之前已看到" in text
    assert "在 #1、#2 的报错之后才发出" in text
    assert text.count("ready 别名") == 1


def test_tied_first_complete_prior_pages_are_only_a_reading_direction():
    raw = _raw([query(ADDRESS, OK), query(ADDRESS + " ", OK)], [query(IP, err=BAD_IP)])
    note = endpoint_groups.markdown(endpoint_groups.inspect(raw))
    assert "先看 #1、#2" in note and "旧回包不能证明当前状态" in note
    assert "未核实到地址和端口" in endpoint_groups.markdown(
        endpoint_groups.inspect(_raw([query(BOTH, err=BAD_IP)]))
    )


def test_requested_attributes_replace_broad_completion_language_in_local_summary(tmp_path):
    from test_endpoint_port_fields import need, page
    from test_endpoint_query import REQUIRED

    raw = _raw([query(REQUIRED, err=ITERATE), query(need("{protocol}"), err=ITERATE)], [page(".port", [8080])])
    src, out = save(tmp_path / "trace.json", raw), tmp_path / "batch"
    review.prepare(src, out, tool_checks=True)
    local = out / "local"
    (ticket,) = load(local / "index.json")
    saved = load(local / ticket / "endpoint_groups.json")
    (broad,) = saved["groups"]
    assert broad["first_full"] == [3]
    assert [g["first_full"] for g in saved["requested"]] == [[3], []]
    doc = (local / "endpoint_groups.md").read_text(encoding="utf8")
    assert "未核实到传输协议" in doc and doc.count("先看 #3") == 1
    assert "可对照 **#1**" in doc and "可对照 **#1、#2**" not in doc
    coarse = (local / "tool_checks.md").read_text(encoding="utf8")
    assert "只核对数字端口" in coarse and "所需字段已出现" not in coarse
