"""The focus view is local and can be rebuilt without a grading packet."""

import json
from copy import deepcopy

import pytest
from test_claim_focus_guards import PRIVATE, _answer, base
from test_failure_timing import ok
from test_frontend_failures import SECRET, text

from scripts import trajectory_review
from triage import claim_focus, trajectory


@pytest.mark.parametrize("card", [True, False])
def test_report_order_and_calls_are_independent_of_the_archive_order(card):
    raw = base(card)
    report = trajectory.parse_report(raw)
    report["root_causes"].reverse()
    service = report["root_causes"][0]["object"]
    report["not_causes"] = [{"object": f"boutique/deployment/{service}", "why": PRIVATE}]
    _answer(raw, report)
    raw["tool_calls"].reverse()
    view = claim_focus.project(raw)
    assert view["roots"] == [
        {"claim": "root_causes.0", "role": "secondary", "services": [service]},
        {"claim": "root_causes.1", "role": "primary", "services": ["productcatalogservice"]},
    ]
    failure = view["failure"]
    assert failure["field"] == "root_causes.0.explains"
    assert failure["related_exclusions"] == ["not_causes.0"]
    assert failure["reported_service"] == service
    assert failure["calls"] == [1, 2] and failure["call"] == 2
    assert [failure[k] for k in ("visible_from", "support_visible_from", "report_turn")] == [2, 3, 3]
    assert view["complaint"]["slow_checkout_not_failed_min"] == (3 if card else 4)
    md = claim_focus.markdown(view)
    assert "第 2 轮" in md and "第 3 轮" in md and "是否相同" in md
    assert ("同一请求有拒卡" if card else "是否发生在窗口外仍未确定") in md
    assert all(s not in md + json.dumps(view) for s in (SECRET, PRIVATE, "frontend-abc"))


@pytest.mark.parametrize("card,unmatched", [(True, 2), (False, 1)])
def test_only_distinct_checkouts_can_overflow_the_available_slots(card, unmatched):
    raw = base(card)
    rows = [ok(i) for i in range(10, 19)]
    body = text(rows + rows[-3:])
    raw["messages"][4]["content"] = raw["tool_calls"][1]["result"]["data"] = body
    view = claim_focus.project(raw)
    assert view["checkout_200"] == {"count": 9, "min_ms": 180, "max_ms": 180, "not_matched_min": unmatched}
    assert f"至少 {unmatched} 笔无法" in claim_focus.markdown(view)


@pytest.mark.parametrize("page", [0, 1])
@pytest.mark.parametrize("damage", ["missing", "mismatch", "nonzero"])
def test_both_the_failure_and_the_comparison_must_have_checked_sources(page, damage):
    raw = base(False)
    saved = raw["tool_calls"][page]["result"]
    if damage == "missing":
        del saved["data"]
    elif damage == "mismatch":
        saved["data"] += PRIVATE
    else:
        saved["return_code"] = 1
    assert not claim_focus.markdown(claim_focus.project(raw))


@pytest.mark.parametrize("field", ["extra", "action", "withdrawal", "reserved", "alias", "wrong_pod", "gap"])
def test_unresolved_subjects_or_context_are_left_in_place(field):
    raw = base(True)
    report = trajectory.parse_report(raw)
    main, second = report["root_causes"]
    if field == "extra":
        second["plan"] = PRIVATE
    elif field == "action":
        main["actions"] = [PRIVATE]
    elif field == "withdrawal":
        report["explanation"] = "撤回先前对下单耗时的结论。"
    elif field == "reserved":
        raw["route_counts"] = {}
    elif field == "alias":
        second["object"] = "paymentservice（frontend）"
    elif field == "wrong_pod":
        second["object"] = "boutique/pod/paymentservice-aaaaaaaaa-12345"
    else:
        report["unexplained"] = [f"paymentservice 导致额外延迟。{PRIVATE}"]
    _answer(raw, report)
    view = claim_focus.project(raw)
    assert view["state"] == "unchanged" and len(view["roots"]) == 2
    assert not claim_focus.markdown(view) and "failure" not in view


@pytest.mark.parametrize("raw", [None, {}, {"record_only": True}])
def test_invalid_trace_does_not_invent_a_claim(raw):
    assert claim_focus.project(raw) == {"version": 1, "state": "abstain", "roots": []}


def test_no_side_channel_from_a_saved_projection_or_labels():
    raw = base(True)
    view = claim_focus.project(raw)
    changed = deepcopy(raw)
    changed.update(grades=[PRIVATE], case_id=PRIVATE, focus={"claim": "root_causes.0"})
    assert claim_focus.project(changed) == view
    changed["result"] += PRIVATE
    assert claim_focus.project(changed)["state"] == "abstain"


def test_private_note_only_never_a_reviewer_instruction(tmp_path):
    raw = base(False)
    path = tmp_path / "trace.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    out = tmp_path / "private-review"
    result = trajectory_review.prepare(path, out)
    assert result["focus_notes"] == 1 and not result["baseline_edits"]
    (packet,) = (out / "packets").glob("*.json")
    folder = out / "local" / packet.stem
    assert json.loads(packet.read_bytes())["trace"] == trajectory.review(raw)
    assert json.loads((folder / "focus.json").read_bytes()) == claim_focus.project(raw)
    assert json.loads((folder / "candidate.json").read_bytes())["state"] == "unchanged"
    assert "root_causes.1.explains" in (out / "local/focus.md").read_text(encoding="utf8")
    assert json.loads(path.read_bytes()) == raw
