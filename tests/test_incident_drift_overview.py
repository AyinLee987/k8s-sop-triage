"""Exercise the real single-incident publisher and the receiver's chat shape."""

import pytest
from test_drift_metadata_rows import _origin
from test_endpoint_query import BAD_IP, IP, query
from test_incident_chat import _chat, _through_receiver
from test_incident_drift import _time_record, mixed
from test_incident_overview import _page
from test_tool_localization_query import _raw
from test_trajectory_draft import prepare_one, save

from scripts import (
    incident_drift,
    incident_drift_audit,
    review_queue,
    trajectory_review,
)

_HEADING = "## 先核对第 1 轮的工具请求"


@pytest.mark.parametrize("alias", ["messages", "conversation_history"])
def test_receiver_displays_earlier_silent_draft_and_keeps_old_reply_hint(tmp_path, alias):
    raw = _raw([_origin()], [query(IP, err=BAD_IP)])
    raw["tool_calls"].reverse()
    saved, text = _through_receiver(tmp_path, _chat(raw, alias))
    first, _, old = text.partition("## 最早能核对的工具问题")
    assert _HEADING in first and "第 1 轮发出 #1" in first
    assert "草稿" in first and "第 3 列" in first and "归档 #2" in first
    assert "归档 #1，第 2 轮发出，发出序号 2" in old
    assert review_queue.first_visible(review_queue.local_entry(saved)).strip() in text
    assert "deployment.kubernetes.io" not in text and "private-" not in text
    assert "prompt_version" not in saved and "num_compactions" not in saved


def test_receiver_keeps_all_siblings_together_and_separates_evidence_times(tmp_path):
    raw = mixed()
    raw["tool_calls"].reverse()
    _, text = _through_receiver(tmp_path, _chat(raw))
    top, _, _ = text.partition("## 最早能核对的工具问题")
    assert _HEADING in top and top.index("发出 #1") < top.index("发出 #2")
    assert "归档 #2，第 2 轮可见回包" in top and "依据草稿核实" in top
    assert top.count("归档 #") == 2


def test_cli_time_field_is_shown_without_a_duplicate_result(tmp_path):
    _, batch, _ = prepare_one(tmp_path, _time_record())
    text = _page(batch)
    assert _HEADING in text and 'end_time 写成了字符串 "null"' in text
    assert "## 最早能核对的工具问题" not in text


def test_already_covered_and_unbound_siblings_leave_the_old_hint_intact(tmp_path):
    for index, raw in enumerate([_raw([query(IP, err=BAD_IP)]), mixed()]):
        if index:
            raw["tool_calls"][1]["result"]["data"] += "private-change"
        directory = tmp_path / str(index)
        directory.mkdir()
        _, batch, _ = prepare_one(directory, raw)
        text = _page(batch)
        old = review_queue.first_visible(review_queue.local_entry(raw)).strip()
        assert old and old in text and _HEADING not in text


def test_independent_tool_review_still_warns_about_bad_final_answer(tmp_path):
    raw = _raw([_origin()])
    raw["result"] = raw["messages"][-1]["content"] = "not a diagnosis"
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert _HEADING in text and "最终答复仍需人工确认" in text
    del raw["prompt_version"]
    assert incident_drift.first_tools(raw, review_queue.local_entry(raw)) is None


def test_interleaved_receipt_preserves_the_old_visibility_check(tmp_path):
    raw = _raw([query(IP, err=BAD_IP)], [_origin()])
    raw["messages"].insert(-1, raw["messages"].pop(3))
    _, batch, _ = prepare_one(tmp_path, raw)
    text = _page(batch)
    assert _HEADING not in text and "第 3 轮可见" in text


def test_independent_failure_cannot_prevent_existing_report(tmp_path, monkeypatch):
    def broken(*args):
        raise RuntimeError("private-page")

    monkeypatch.setattr(incident_drift, "first_tools", broken)
    _, text = _through_receiver(tmp_path, _chat(mixed()))
    assert "## 最早能核对的工具问题" in text and _HEADING not in text
    assert "private-page" not in text


@pytest.mark.parametrize("reverse", [False, True])
def test_only_the_single_private_overview_changes(tmp_path, reverse):
    raw = mixed()
    src = save(tmp_path / "trace.json", raw)
    entry = review_queue.local_entry(raw)
    extra = incident_drift._addition(
        incident_drift.first_tools(raw, entry), entry, review_queue.first_visible(entry)
    )
    assert _HEADING in extra
    _, count = incident_drift_audit._compare_pages(src, tmp_path, extra, reverse)
    assert count > 4


def test_batch_without_a_shared_overview_never_runs_the_new_locator(tmp_path, monkeypatch):
    source = tmp_path / "raw"
    source.mkdir()
    for n in (1, 2):
        save(source / f"FL01-r{n}.json", mixed())

    def prohibited(*args):
        pytest.fail("unexpected per-batch enrichment")

    monkeypatch.setattr(incident_drift, "overview", prohibited)
    out = tmp_path / "reviews"
    trajectory_review.prepare(source, out, review_queue=True)
    assert (out / "local/queue.json").is_file()
    assert not (out / "local/overview.md").exists()
