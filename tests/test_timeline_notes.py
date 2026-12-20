"""The offline timeline may point to private diagnostics. The blind protocol cannot."""

import copy
import json

import pytest
from test_failure_timing import cart, ok, sample_report
from test_frontend_failures import SECRET
from test_monitor_alignment import EARLY, LATE, START, example, order
from test_reported_series import PRIVATE, VALUES, record, root

from scripts import trajectory_timeline as timeline
from scripts.trajectory_review import prepare
from triage import timeline_notes
from triage.reviewer import packet
from triage.trajectory import review


def item(raw, code, *, audit=False):
    screen = review(raw)
    saved = copy.deepcopy((raw, screen))
    findings = copy.deepcopy(screen["findings"])
    timeline_notes.extend(raw, screen, findings, include_audit=audit)
    assert (raw, screen) == saved
    assert all(c["code"] != code for c in screen["findings"])
    (issue,) = [c for c in findings if c["code"] == code]
    assert code in timeline_notes.GUIDE and issue["action"] == "check"
    return issue


def test_timing_points_to_the_claim_and_to_evidence_visible_before_that_claim():
    raw = sample_report(cart(), [ok(11, ms=420)], ["different page"])
    timing = item(raw, "completion_time")
    assert timing["focus_turn"] == 4 and timing["calls"] == [1, 2]
    assert timing["claim"] == "root_causes.1.explains" and "无法量化" in timing["suggestion"]
    assert SECRET not in json.dumps(timing)
    coverage = item(raw, "count_scope")
    assert coverage["focus_turn"] == 2 and coverage["calls"][0] == 1


def test_only_opt_in_private_audit_can_use_the_hidden_poll_time(tmp_path):
    src = tmp_path / "FL10-r1.json"
    raw = example([ok(10, timestamp=EARLY)], [order(11), order(12), order(13), ok(14, timestamp=LATE)])
    src.write_text(json.dumps(raw), encoding="utf8")
    standard = timeline.collect(src)
    audit = timeline.collect(src, include_audit=True)
    assert audit["audit"] and not standard["audit"]
    finding = audit["runs"][0]["findings"].pop()
    assert finding == item(raw, "monitor_window", audit=True)
    assert finding["focus_turn"] == 3 and finding["windows"] == [[1, 1, 0, 0], [2, 0, 3, 1]]
    assert finding["sweep"][0] == [0, 3, 0] and finding["sweep"][1] == [1, 3, 2]
    assert all(k not in json.dumps(finding) for k in (SECRET, START, EARLY, LATE, "since"))
    assert audit["runs"] == standard["runs"]
    raw["before"]["since"] = "2026-01-01T00:14:00Z"
    src.write_text(json.dumps(raw), encoding="utf8")
    assert timeline.collect(src) == standard
    assert item(raw, "monitor_window", audit=True)["windows"] == [[1, 1, 0, 0], [2, 4, 0, 0]]
    raw.pop("before")
    src.write_text(json.dumps(raw), encoding="utf8")
    with pytest.raises(ValueError, match="historical"):
        timeline.collect(src, include_audit=True)


def test_same_terminal_series_in_viewer_and_local_index_never_enters_packet(tmp_path):
    src = tmp_path / "FL10-r1.json"
    raw = record(root())
    src.write_text(json.dumps(raw), encoding="utf8")
    folder = tmp_path / "batch"
    assert prepare(src, folder)["series_notes"] == 1
    local = folder / "local"
    (ticket,) = json.loads((local / "index.json").read_bytes())
    note = (local / "series.md").read_text(encoding="utf8")
    assert "160 毫秒" in note and "约 149" in note and VALUES not in note and PRIVATE not in note
    task = json.loads((folder / "packets" / (ticket + ".json")).read_bytes())
    assert task == packet(review(raw), ticket)
    assert "payment_series" not in json.dumps(task)
    series = item(raw, "payment_series")
    assert series["calls"] == [] and series["focus_turn"] == 2
    assert "160 毫秒" in series["suggestion"]
    payload = json.dumps(timeline.collect(src))
    assert VALUES not in payload and PRIVATE not in payload


def test_subset_and_500_cards_report_only_counts_and_eligible_replacements():
    from test_log_coverage import POD, page
    from test_log_coverage import record as limited
    from test_log_status import STAMP, Q
    from test_log_status import record as logs

    raw = limited([page(omitted=7)])
    subset = item(raw, "log_subset")
    assert subset["calls"] == [1] and subset["focus_turn"] == 2
    assert subset["draft_field"] == subset["claim"] == "not_causes.0.why"
    assert "展示不全" in subset["suggestion"] and "省略 7 行" in subset["cards"][0]["text"]
    assert POD not in json.dumps(subset)
    raw = limited([page(omitted=7)], why="日志无错误、无 500")
    skipped = item(raw, "log_subset")
    assert "draft_field" not in skipped and skipped["suggestion"] is None

    status = item(
        logs([{"timestamp": STAMP}, {"message": "request complete", "http.resp.status": 500}]), "status_field"
    )
    assert status["focus_turn"] == 2 and status["calls"] == [1]
    assert "1 行" in status["cards"][0]["text"]
    assert "时间戳 1 行" in status["cards"][1]["text"]
    assert all(s not in json.dumps(status) for s in (Q, STAMP, "http.resp.status", SECRET))


def test_approximate_arithmetic_never_labeled_as_an_edit():
    check = item(record(root(explains="用户侧下单中位 241ms")), "payment_series")
    assert not check["suggestion"] and "draft_field" not in check
    exact = item(record(root()), "payment_series")
    assert exact["draft_field"] == "root_causes.0.explains"
    assert exact["claim"] == "root_causes.0.evidence.1"


def test_stage_information_is_anchored_to_visible_response_only(tmp_path):
    from test_log_stages import POD, STAMP, TERM, page
    from test_log_stages import record as empty

    raw = empty(page(), page(17, 3, 3, filter="null"))
    screen = review(raw)
    src = tmp_path / "FL02-r1.json"
    src.write_text(json.dumps(raw), encoding="utf8")
    data = timeline.collect(src)
    [run] = data["runs"]
    assert run["events"] == screen["events"]
    assert [p["stage"] for p in run["empty"]] == ["time", "exclude"]
    assert run["empty"][1]["identical"]
    assert run["empty"][0]["bounds"]["without_window"] == [43, 43]
    for p in run["empty"]:
        event = run["events"][p["call"] - 1]
        assert p["visible_from"] == event["visible_from"] > event["turn"]
    assert not any(f["code"] == "empty_page" for f in run["findings"])
    payload = json.dumps(data, ensure_ascii=False)
    for s in (TERM, STAMP, POD, "original", "record_digest", "before_digest"):
        assert s not in payload


@pytest.mark.parametrize("card", [False, True])
def test_timing_preview_matches_only_the_fresh_plan_and_excludes_private_context(card):
    from test_latency_counts import CARD, CART, source

    raw = source(CARD if card else CART, card)
    info = item(raw, "completion_time")
    plan = timeline_notes.wording.plan(raw, review(raw), None, None, None)
    (edit,) = plan["edits"]
    assert info["claim"] == info["draft_field"] == edit["field"]
    assert info["draft_scope"] == ("field" if card else "suffix")
    assert info["suggestion"] == edit["replacement"]
    assert info["focus_turn"] == plan["report_turn"]
    assert info["evidence_turn"] == edit["visible_from"] == 3
    assert info["calls"] == edit["calls"]
    public = json.dumps(info, ensure_ascii=False)
    for marker in (CARD, CART, SECRET, "00:00:00", "5.00%", "220 ms", "before_digest", "record_digest"):
        assert marker not in public


@pytest.mark.parametrize("alter", ["none", "field", "code", "calls", "visible_from"])
def test_no_timing_draft_from_a_summary_or_another_edit_in_the_same_field(monkeypatch, alter):
    from test_latency_counts import CARD, source

    raw = source(CARD)
    plan = timeline_notes.wording.plan(raw, review(raw), None, None, None)
    (edit,) = plan["edits"]
    if alter == "none":
        plan = None
    else:
        edit[alter] = {
            "field": "root_causes.0.explains",
            "code": "series_median",
            "calls": [2],
            "visible_from": 1,
        }[alter]
    monkeypatch.setattr(timeline_notes.wording, "plan", lambda *_: plan)
    info = item(raw, "completion_time")
    assert info["suggestion"] is None and "draft_field" not in info and "draft_scope" not in info
    assert info["cards"] and info["calls"] == [1, 2]


def test_successful_checkout_totals_link_to_each_contributing_page_only_once():
    page = ok(10, ms=300)
    raw = sample_report([page], [page, ok(11, ms=390), ok(12)], cart())
    info = item(raw, "completion_time")
    assert info["calls"] == [3, 1, 2]
    assert info["focus_turn"] == info["evidence_turn"] == 4
    failed, successful = info["cards"]
    assert failed["call"] == 3 and successful["call"] is None
    assert successful["sources"] == [{"call": 1, "count": 1}, {"call": 2, "count": 2}]
    assert "3 笔" in successful["title"]
    assert "draft_field" in info
