"""Single-page positive evidence, decision time and the rejected text recognizer."""

import copy
import json
from pathlib import Path

import pytest
from test_visible_failures import CODE, POD, logs, pair, record

from experiments.log_sample import denial_baseline
from scripts.trajectory_review import prepare
from triage import log_coverage, timeline_notes, visible_claims, wording
from triage.reviewer import packet, propose
from triage.trajectory import review


def run(raw):
    saved = copy.deepcopy(raw)
    screen = review(raw)
    view = log_coverage.inspect(raw, screen)
    plan = wording.plan(raw, screen, None, view, None)
    assert saved == raw
    return screen, view, plan


def find(screen):
    return [item for item in screen["findings"] if item["code"] == "visible_log_conflict"]


@pytest.mark.parametrize("omitted", [0, 20])
@pytest.mark.parametrize(
    "phrase,measure",
    [
        ("日志无错误", "paired_errors"),
        ("没有错误日志", "paired_errors"),
        ("前端日志中未见报错", "paired_errors"),
        ("frontend 的日志里未发现任何 ERROR", "paired_errors"),
        ("日志中没有 HTTP 500", "http_500"),
        ("日志无 500", "http_500"),
        ("日志 500 次数为零", "http_500"),
        ("日志无5xx", "http_5xx"),
        ("日志中没有 HTTP 5XX 响应", "http_5xx"),
    ],
)
def test_decision_uses_first_visible_counterexample_even_when_more_lines_exist(phrase, measure, omitted):
    e, d = pair()
    message = "CPU 正常，" + phrase + "；无重启。"
    page = logs(e, d, omitted=omitted)
    raw = record([page], [page], obj="frontend", why=message)
    screen, view, plan = run(raw)
    assert screen["state"] == "review" and screen["turns"] == 3
    (issue,) = find(screen)
    assert issue["claim"] == "not_causes.0" and issue["calls"] == [1] and issue["action"] == "check"
    fact = view["items"][0]["counterexample"]
    assert fact["count"] == 1 and fact["measure"] == measure and fact["visible_from"] == 2
    assert "调用 #1" in log_coverage.markdown(view) and "其他记录" not in log_coverage.markdown(view)
    assert "未展示" not in wording.markdown(plan)
    assert "调用 #1" in wording.markdown(plan)
    preview = wording.preview(raw, plan)["fields"][0]
    assert (
        preview["removed"] == phrase and preview["after"] == "CPU 正常，" + preview["inserted"] + "；无重启。"
    )
    assert "1 笔" in preview["inserted"] and "待核实" in preview["inserted"]
    assert not propose(packet(screen, "demo"))["edits"]
    findings = copy.deepcopy(screen["findings"])
    timeline_notes.extend(raw, screen, findings)
    (enrich,) = [item for item in findings if item["code"] == "visible_log_conflict"]
    assert enrich["draft_field"] == "not_causes.0.why"
    assert enrich["calls"] == [1] and enrich["focus_turn"] == 3 and "第 2 轮" in enrich["detail"]
    assert POD not in json.dumps([view, plan, findings])


@pytest.mark.parametrize(
    "why",
    [
        "日志没有出现数据库连接错误",
        "服务端日志没有报错",
        "前端没有连续五分钟返回 500",
        "日志中状态码大于 500 的请求数为 0",
        "只有确认日志无报错，才可以关闭排查项",
        "日志里没有 HTTP 503",
        "上一班说日志无错误",
        "取样时日志无错误",
        "日志报错未必来自前端",
        "有 500，调用下游时没有 500",
        "日志无明显错误",
        "前端日志没有第二个错误",
        "日志无错误？",
        "日志无错误，无 500",
        "排查模板要求“日志无错误”",
        "日志只返回了 HTTP 500 但无错误级别的其他记录",
        "如果日志无错误，可以排除 CPU",
        "日志无错误，重启后再看",
        "调用失败，日志无错误",
        "日志无错误。之前的结论已撤回。",
        "日志无错误，CPU 正常才可排除",
        "无新错误日志",
        "日志无错误；CPU 仅有 2%？",
        "日志无错误\n需要再确认",
        "日志没有 500 ms 的请求",
    ],
)
def test_no_conflict_or_edit_for_qualifiers_or_other_assertions(why):
    raw = record([logs(*pair())], obj="frontend", why=why)
    screen, _, plan = run(raw)
    assert not find(screen) and not plan


@pytest.mark.parametrize(
    "why,status,conflict",
    [
        ("日志没有 HTTP 500", 500, True),
        ("日志没有 HTTP 500", 503, False),
        ("日志没有 HTTP 5xx", 503, True),
        ("日志没有 HTTP 5xx", 499, False),
        ("日志没有报错", 500, False),
        ("日志没有 500", 200, False),
    ],
)
def test_status_is_neither_severity_nor_every_5xx(why, status, conflict):
    _, d = pair()
    raw = record([logs({**d, CODE: status})], obj="frontend", why=why)
    screen, _, plan = run(raw)
    assert bool(find(screen)) == bool(plan) == conflict


@pytest.mark.parametrize(
    "target",
    [
        "cartservice",
        "frontend-other",
        "frontend 和 cartservice",
        "other/frontend",
        "service/frontend-extra",
        "frontend 的 sidecar",
        "frontend-unknown",
    ],
)
def test_never_use_a_different_target(target):
    screen, _, plan = run(record([logs(*pair())], obj=target))
    assert not find(screen) and not plan


def test_first_matching_pod_not_first_page_or_unmatched_error():
    e, d = pair()
    raw = record(
        [logs(*pair("another"), pod_name="frontend-other")], [logs(d)], [logs(e, d)], obj="boutique/pod/" + POD
    )
    screen, _, plan = run(raw)
    assert find(screen)[0]["calls"] == [3] and plan["edits"][0]["calls"] == [3]
    raw["messages"][5]["content"] = logs(d)[1]
    with pytest.raises(ValueError, match="does not match"):
        wording.preview(raw, plan)
    assert not find(review(raw))


def test_provider_failure_does_not_become_a_diagnosis():
    raw = record([logs(*pair())], obj="frontend")
    raw["finish_reason"] = "length"
    screen, view, plan = run(raw)
    assert screen["state"] == "abstain" and not view and not plan


def test_output_is_local_and_anonymous_summary_preserves_grade(tmp_path):
    raw = record([logs(*pair())], obj="frontend")
    src = tmp_path / "FL97-r1.json"
    out = tmp_path / "report"
    src.write_text(json.dumps(raw), encoding="utf-8")
    summary = prepare(src, out)
    assert summary["coverage_notes"] == 1 and summary["baseline_edits"] == 0
    assert "HTTP 5xx" in (out / "local/coverage.md").read_text(encoding="utf-8")
    (pkt,) = (out / "packets").glob("*.json")
    text = pkt.read_text(encoding="utf-8")
    assert "visible_log_conflict" in text and "paired_errors" not in text
    assert all(k not in text for k in (POD, "private-browser", "synthetic-id", "private detail"))
    assert json.loads(src.read_bytes()) == raw


@pytest.mark.parametrize(
    "bank,positive,negative,hits,false_alarms",
    [
        ("visible_claims", 24, 32, 15, 0),
        ("visible_holdout", 30, 30, 1, 1),
    ],
)
def test_transfer_experiment_rejected_free_text_matching(bank, positive, negative, hits, false_alarms):
    rows = json.loads((Path(__file__).parent / "fixtures" / (bank + ".json")).read_bytes())
    assert len({x["why"] for x in rows}) == len(rows) == positive + negative
    assert sum(x["conflicts"] for x in rows) == positive
    found = [r for r in rows if denial_baseline.screen_only(r["why"])]
    assert sum(x["conflicts"] for x in found) == hits
    assert len(found) == hits + false_alarms
    # A narrow grammar should abstain on these complex claims. If it grows,
    # audit misses separately. They are not true negatives.
    assert not any(visible_claims.denial(r["why"]) for r in rows)
    for r in rows:
        screen, _, plan = run(record([logs(*pair())], obj="frontend", why=r["why"]))
        assert not find(screen) and not plan


@pytest.mark.parametrize(
    "bad",
    [
        "- Log source: Previous only",
        "- Container(s): Multiple containers",
        " - Container: proxy",
        "- Pod Name: frontend-other",
        "- namespace: other",
        "Pod: frontend-other",
    ],
)
def test_contradictory_target_must_not_fall_back_to_omission_advice(bad):
    args, text = logs(*pair(), omitted=2)
    text = text.replace("- Pod:", bad + "\n- Pod:")
    screen, view, plan = run(record([(args, text)], obj="frontend"))
    assert not find(screen) and not view and not plan


@pytest.mark.parametrize("problem", ["wrong_id", "wrong_echo", "reported", "top_error"])
def test_inconsistent_tool_reply_must_not_trigger_other_advice(problem):
    args, text = logs(*pair(), omitted=2)
    echo = {**args}
    meta = {"tool_name": "fetch_pod_logs", "tool_call_id": "internal-call-0"}
    if problem == "wrong_id":
        meta["tool_call_id"] = "wrong"
    if problem == "wrong_echo":
        echo["namespace"] = "other"
    text = (
        f"Params used for the tool call: {json.dumps(echo)}. The tool call output follows on the next line.\n"
        f"tool_call_metadata={json.dumps(meta)}\n{text}"
    )
    raw = record([(args, text)], obj="frontend")
    if problem == "reported":
        raw["tool_calls"][0]["result"]["error"] = "failure"
    if problem == "top_error":
        raw["tool_calls"][0]["error"] = "failure"
    screen, view, plan = run(raw)
    assert not find(screen) and not view and not plan


@pytest.mark.parametrize(
    "changes",
    [
        {"namespace": "other"},
        {"pod_name": "frontend-other"},
        {"pod": "another"},
        {"container": "unexpected"},
    ],
)
def test_explicit_source_conflict_on_either_line_withdraws_both_claims(changes):
    e, d = pair()
    for rows in [({**e, **changes}, d), (e, {**d, **changes})]:
        screen, view, plan = run(record([logs(*rows, omitted=2)], obj="frontend"))
        assert not find(screen) and not view and not plan


@pytest.mark.parametrize(
    "left,right,valid",
    [
        ("14:00:00Z", "14:02:00Z", True),
        ("14:01:00.041000001Z", "14:01:01Z", False),
        ("14:01:00Z", "14:01:00.041999999Z", False),
        ("14:00:00-00:00", "14:01:01Z", False),
        ("15:00:00Z", "16:00:00Z", False),
        ("16:00:00Z", "15:00:00Z", False),
        ("22:00:00+08:00", "22:02:00+08:00", True),
    ],
)
def test_absolute_application_time_conflict_precludes_rewrite(left, right, valid):
    page = logs(*pair(), omitted=2, start_time="2026-01-02T" + left, end_time="2026-01-02T" + right)
    screen, view, plan = run(record([page], obj="frontend"))
    assert bool(find(screen)) == bool(view) == bool(plan) == valid


@pytest.mark.parametrize(
    "why",
    [
        "CPU 正常时，日志无错误",
        "Pod 重启前，日志无错误",
        "CPU 正常；上午10点前，日志无错误",
        "日志无错误，CPU 正常；这是猜测",
        "日志无错误，CPU 正常；不知道这是否真实",
    ],
)
def test_qualified_statement_cannot_be_edited_by_the_omission_check(why):
    screen, _, plan = run(record([logs(*pair(), omitted=2)], obj="frontend", why=why))
    assert not find(screen) and not plan


def test_offline_controls_hold_visible_pages_fixed_and_do_not_change_the_source(tmp_path):
    from experiments.log_sample import claim_replay

    src = tmp_path / "FL02-r1.json"
    raw = record([logs(*pair())], obj="frontend", why="仅核对了前端日志")
    src.write_text(json.dumps(raw), encoding="utf-8")
    data = claim_replay.run(src)
    assert data["original_flags"] == 0 and data["eligible"] == 1
    assert data["synthetic_flags"] == {k: int(k in ("paired", "status")) for k in claim_replay.CASES}
    assert json.loads(src.read_bytes()) == raw
    assert "private" not in json.dumps(data)


def test_counterexample_cites_one_matching_pair_by_displayed_position_not_any_error():
    e, d = pair()
    another = pair("other", **{CODE: 503})[1]
    raw = record([logs(another, "unrelated", d, e, d, e, omitted=123)], obj="frontend")
    _, view, plan = run(raw)
    fact = view["items"][0]["counterexample"]
    assert fact["count"] == 1 and fact["completion_line"] == 3 and fact["error_line"] == 4
    for text in (log_coverage.markdown(view), wording.markdown(plan)):
        assert "第 4 行错误记录与第 3 行完成记录" in text
    plan["edits"][0]["citation"] = "第 6 行错误记录"
    with pytest.raises(ValueError, match="does not match"):
        wording.preview(raw, plan)
    for key, expected in [("500", 3), ("5xx", 1)]:
        raw = record([logs(another, "unrelated", d, e, d, e)], obj="frontend", why="日志无 HTTP " + key)
        _, view, plan = run(raw)
        fact = view["items"][0]["counterexample"]
        assert fact["completion_line"] == expected and "error_line" not in fact
