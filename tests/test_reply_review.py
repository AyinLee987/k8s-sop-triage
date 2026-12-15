"""Synthetic reply headers and bodies only, including two same-query returns with swapped identities."""

import json

import pytest
from test_route_sample_proof import case
from test_tool_evidence_controls import _case
from test_trajectory_draft import load, prepare_one
from test_trajectory_review import POD, metric, sidecar_log, sidecar_record

from scripts import reply_evidence_repro, trajectory_cost, trajectory_timeline
from triage import reply_review, reviewer, sample_match, tool_evidence, trajectory


@pytest.mark.parametrize(
    "defect,code",
    [
        ("id", "return_id"),
        ("name", "return_tool"),
        ("echo", "echo_parameters"),
        ("namespace", "saved_parameters"),
        ("error", "status"),
        ("payload", "saved_body"),
        ("header", "header"),
    ],
)
def test_source_note_and_timeline_link_the_visible_turn_without_exporting_metadata(tmp_path, defect, code):
    raw, call = _case("sidecar", defect)
    if defect == "error":
        call["error"] = "NEVER_EXPORT"
    if defect == "payload":
        call["result"]["data"] = "NEVER_EXPORT"
    if defect == "header":
        m = raw["messages"][3]
        m["content"] = m["content"].replace('"tool_name":', '"tool_name":"NEVER_EXPORT","tool_name":')
    _, batch, path = prepare_one(tmp_path, raw)
    note = load(path.with_name("replies.json"))
    index = (batch / "local/replies.md").read_text(encoding="utf8")
    assert note == {
        "version": 1,
        "rows": [
            {
                "call": 2,
                "turn": 2,
                "visible_from": 3,
                "tool": "fetch_pod_logs",
                "status": "success",
                "reason": code,
            }
        ],
    }
    assert reply_review.REASONS[code] in index
    assert not load(path.with_name("baseline.json"))["edits"]
    packet = load(batch / "packets" / f"{path.parent.name}.json")
    assert "tool_reply" not in json.dumps(packet)
    demo = tmp_path / trajectory_cost.FILES[0]
    demo.write_text(json.dumps(raw), encoding="utf8")
    timeline = trajectory_timeline.collect(demo)
    assert timeline["guide"]["tool_reply"][0] == reply_review.TITLE
    (item,) = [i for i in timeline["runs"][0]["findings"] if i["code"] == "tool_reply"]
    assert item["focus_turn"] == 3 and item["calls"] == [2] and item["action"] == "check"
    public = index + json.dumps([packet, note, timeline], ensure_ascii=False)
    assert all(s not in public for s in ("NEVER_EXPORT", "another-call", "another-tool", "synthetic-2", POD))


def test_busy_reply_from_a_future_request_does_not_authorize_a_rewrite():
    raw = sidecar_record(metric(), sidecar_log(body="idle"), sidecar_log())
    for k in (3, 5):
        m = raw["messages"][k]
        prefix = {"tool_name": "fetch_pod_logs", "tool_call_id": m["tool_call_id"]}
        m["content"] = "tool_call_metadata=" + json.dumps(prefix) + "\n" + m["content"]
    assert not reviewer.propose(reviewer.packet(trajectory.review(raw), "ticket"))["edits"]
    x, y = raw["messages"][3], raw["messages"][5]
    x["content"], y["content"] = y["content"], x["content"]
    trace = trajectory.review(raw)
    task = reviewer.packet(trace, "ticket")
    assert not reviewer.propose(task)["edits"]
    assert [(r["call"], r["visible_from"], r["reason"]) for r in reply_review.inspect(raw, trace)["rows"]] == [
        (2, 3, "return_id"),
        (3, 4, "return_id"),
    ]
    # A valid later return may be out of order. Neither tool result is allowed to change its own ID.
    trace["events"][1]["visible_from"] = 2
    assert not reply_review.inspect(raw, trace)


@pytest.mark.parametrize(
    "field,value",
    [("namespace", "different"), ("pod", "other-pod"), ("pod_name", "other-pod"), ("msg", "idle")],
)
def test_busy_row_with_a_contradictory_origin_or_message_is_not_support(field, value):
    reply = json.dumps({"message": "collector busy", field: value})
    raw = sidecar_record(metric(), sidecar_log(body=reply))
    assert not reviewer.propose(reviewer.packet(trajectory.review(raw), "ticket"))["edits"]


@pytest.mark.parametrize(
    "changed",
    [None, "Pod", "Namespace", "Container", "Container(s)", "Log source", "duplicate", "partial"],
)
def test_footer_must_not_redirect_busy_log_to_another_source(changed):
    bar = "=" * 80
    lines = [f"- Pod: {POD}", "- Namespace: boutique", "- Container: log-shipper"]
    if changed == "duplicate":
        lines.append(lines[0])
    elif changed and changed != "partial":
        lines.append(f"- {changed}: another")
    body = "\n".join(
        [
            "collector busy",
            bar,
            "LOG QUERY METADATA",
            bar,
            *lines,
            "Total logs found before filtering: 1",
            "Display: Showing all 1 logs",
            bar,
        ]
    )
    if changed == "partial":
        body = body[:-1]
    raw = sidecar_record(metric(), sidecar_log(body=body))
    task = reviewer.packet(trajectory.review(raw), "ticket")
    assert bool(reviewer.propose(task)["edits"]) is (changed is None)


@pytest.mark.parametrize(
    "name,key",
    [
        ("kubernetes_tabular_query", "filter_pattern"),
        ("kubernetes_jq_query", "namespace"),
        ("kubernetes_count", "label_selector"),
    ],
)
def test_only_known_kubernetes_omissions_are_allowed(name, key):
    assert tool_evidence.parameters_match(name, {key: None}, {})
    assert not tool_evidence.parameters_match(name, {key: "null"}, {})
    assert not tool_evidence.parameters_match(name, {key: 1}, {key: True})
    assert not tool_evidence.parameters_match(name, {"unknown": None}, {})
    assert not tool_evidence.parameters_match(name, {}, {key: None})


def test_log_default_is_directional():
    assert tool_evidence.parameters_match("fetch_pod_logs", {}, {"exclude_filter": None})
    assert not tool_evidence.parameters_match("fetch_pod_logs", {"exclude_filter": None}, {})
    assert not tool_evidence.parameters_match("fetch_pod_logs", {}, {"exclude_filter": "null"})
    assert not tool_evidence.parameters_match("fetch_pod_logs", {}, {"filter": None})


def test_inner_id_does_not_grant_credit_for_private_sample_overlap():
    raw, sample = case(False, table="legacy")
    assert sample_match.diagnose(raw, sample)["matched"] == 2
    for msg in raw["messages"]:
        if msg["role"] == "tool":
            msg["content"] = (
                'tool_call_metadata={"tool_name":"fetch_pod_logs","tool_call_id":"unrelated"}\n'
                + msg["content"]
            )
    out = sample_match.diagnose(raw, sample)
    assert out["reason"] == "frontend" and "matched" not in out


def test_displace_one_header_at_a_time_without_mutating_any_input():
    raw, _ = _case("sidecar")
    before = json.dumps(raw)
    assert reply_evidence_repro.challenge(raw) == {
        "runs": 1,
        "calls": 2,
        "localized": 2,
        "success": 2,
        "boutique_pod_metrics": 1,
        "fetch_pod_logs": 1,
    }
    assert json.dumps(raw) == before
    raw, _ = _case("sidecar", "id")
    with pytest.raises(ValueError, match="baseline"):
        reply_evidence_repro.challenge(raw)


def test_malformed_diagnosis_can_still_localize_an_independently_linked_return():
    raw, _ = _case("sidecar", "id")
    raw["messages"][-1]["content"] = raw["result"] = "no structured decision"
    trace = trajectory.review(raw)
    assert trace["state"] == "abstain"
    assert reply_review.inspect(raw, trace)["rows"][0]["call"] == 2
    raw["error"] = "fatal"
    assert reply_review.inspect(raw, trajectory.review(raw)) is None
