"""Only handcrafted, visible tool pages. No historical traces or external tools."""

import copy
import json

import pytest

from triage import log_coverage
from triage.trajectory import review

POD = "cartservice-private-pod"
PRIVATE = "never-export-this"
TOOL = "fetch_pod_logs"
BAR = "=" * 80


def page(*lines, omitted=0, total=None, **changes):
    lines = lines or (PRIVATE,)
    n = len(lines)
    available = n + omitted
    params = {"namespace": "boutique", "pod_name": POD, "limit": n, "start_time": -60, **changes}
    selected = "filtered " if total or omitted else ""
    display = (
        f"latest {n} of {available:,} {selected}logs ({omitted:,} omitted)"
        if omitted
        else f"all {n} {selected}logs"
    )
    footer = [
        BAR,
        "LOG QUERY METADATA",
        BAR,
        f"- Pod: {params['pod_name']}",
        f"- Namespace: {params['namespace']}",
        f"Total logs found before filtering: {total if total is not None else available:,}",
        f"Display: Showing {display}",
        BAR,
    ]
    return params, "\n".join([*lines, *footer])


def record(*turns, why="日志无错误", obj="cartservice"):
    messages, calls = [], []
    for pages in turns:
        requests, replies = [], []
        for params, content in pages:
            cid = f"internal-call-{len(calls)}"
            requests.append({"id": cid, "function": {"name": TOOL, "arguments": json.dumps(params)}})
            replies.append({"role": "tool", "tool_call_id": cid, "content": content})
            calls.append(
                {"tool_name": TOOL, "tool_call_id": cid, "result": {"status": "success", "data": PRIVATE}}
            )
        messages.append({"role": "assistant", "tool_calls": requests})
        messages.extend(reversed(replies))
    report = {"root_causes": [], "not_causes": [{"object": obj, "why": why}], "unexplained": []}
    result = json.dumps(report, ensure_ascii=False)
    messages.append({"role": "assistant", "content": result})
    return {"tool_calls": calls, "messages": messages, "result": result}


def inspect(raw):
    return log_coverage.inspect(raw, review(raw))


def test_successful_truncated_page_is_a_local_check_without_exposing_identifiers():
    raw = record([page(omitted=1234)], obj="boutique/Deployment/cartservice")
    trace = review(raw)
    assert trace["state"] == "no_flags"
    before = copy.deepcopy((raw, trace))
    view = log_coverage.inspect(raw, trace)
    assert before == (raw, trace)
    assert view == {
        "version": 1,
        "report_turn": 2,
        "items": [
            {
                "claim": "not_causes.0",
                "field": "why",
                "service": "cartservice",
                "pages": [
                    {
                        "call": 1,
                        "visible_from": 2,
                        "kind": "omitted",
                        "before_filtering": 1235,
                        "shown": 1,
                        "available": 1235,
                        "omitted": 1234,
                    }
                ],
            }
        ],
    }
    text = log_coverage.markdown(view)
    assert "not_causes.0.why" in text and "省略 1234 行" in text
    assert "不能相加" in text and "无法确定" in text
    for secret in (POD, PRIVATE, "internal-call", "日志无错误"):
        assert secret not in text + json.dumps(view)


@pytest.mark.parametrize("key", ["filter", "exclude_filter"])
def test_text_selection_and_display_limit_are_distinct(key):
    query = {key: PRIVATE}
    raw = record(
        [page(total=2000, **query), page(omitted=4, total=3200, **query)],
        why="Pod Ready，日志中未见异常",
    )
    view = inspect(raw)
    pages = view["items"][0]["pages"]
    assert [p["kind"] for p in pages] == ["filtered", "filtered_omitted"]
    assert [p["omitted"] for p in pages] == [0, 4]
    assert [p["available"] for p in pages] == [1, 5]
    assert "筛选前共 2000 行" in log_coverage.markdown(view)
    assert PRIVATE not in json.dumps(view) + log_coverage.markdown(view)


def test_same_page_repeated_is_not_an_independent_count_or_a_new_observation():
    query = page(omitted=13)
    raw = record([query], [query])
    raw["tool_calls"].reverse()
    raw["conversation_history"] = raw.pop("messages")
    raw["analysis"] = raw.pop("result")
    view = inspect(raw)
    first, second = view["items"][0]["pages"]
    assert (first["call"], first["visible_from"]) == (2, 2)
    assert (second["call"], second["visible_from"], second["repeat_of"]) == (1, 3, 2)
    assert "与 #2 相同" in log_coverage.markdown(view)


@pytest.mark.parametrize(
    "why",
    [
        "可见日志无错误",
        "仅所查片段中日志无错误",
        "日志无错误，但已截断",
        "最近 20 行日志无错误",
        "过滤后日志无异常",
        "采样结果中日志无报错",
        "有些日志无错误，不代表全部",
        "日志无错误？",
        "并非日志无错误",
        "不是日志无错误；不是自身 CPU",
        "日志无错误；仅指本次所见，不是自身 CPU",
        "日志无错误；不是自身 CPU，而是片段不完整",
        "日志无错误；不是说不报错",
        "“无错误日志”",
        "'无错误日志' 是原文",
        "无错误日志引用",
        "无错误日志可查",
        "上次的结论是「日志无错误」",
        "某个容器日志无错误",
        "istio-proxy 日志无错误",
        "server 日志无错误",
        "指定 container 的日志无错误",
        "边车日志无错误",
        "cartservice-another 日志无错误",
        "cartservice-another 和 cartservice-private-pod 日志无错误",
        "无法确认日志无错误",
        "shippingservice 日志无错误",
        "Pod 正常",
        "只有统计数字",
        "错误日志很多",
        None,
    ],
)
def test_no_warning_for_qualified_uncertain_or_unrelated_reasons(why):
    assert inspect(record([page(omitted=40)], why=why)) is None


@pytest.mark.parametrize(
    "obj", ["cartservice, frontend", "other/cartservice", "cartservice-another", "unknown"]
)
def test_no_guessing_about_the_subject(obj):
    assert not inspect(record([page(omitted=8)], obj=obj))


@pytest.mark.parametrize(
    "service,note",
    [
        ("frontend", "（frontend-abc-123）"),
        ("cartservice", "（Pod cartservice-abc-123）"),
        ("cartservice", " (pod cartservice-abc-123)"),
    ],
)
def test_parenthetical_replica_and_separate_cpu_denial(service, note):
    target = f"boutique/Deployment/{service}{note}"
    why = "Pod 无重启、日志无错误；它内部 100ms 的波动完全由下游决定，不是自身 CPU"
    observed = page(omitted=2, pod_name=f"{service}-abc-123")
    different = page(omitted=5, pod_name=f"{service}-abc-1234")
    assert not inspect(record([different], obj=target, why=why))
    view = inspect(record([different, observed], obj=target, why=why))
    assert [p["call"] for p in view["items"][0]["pages"]] == [2]
    assert view["items"][0]["service"] == service
    assert "abc-123" not in json.dumps(view) + log_coverage.markdown(view)
    assert not inspect(record([observed], obj=target, why="可见" + why))
    assert not inspect(record([page(pod_name=f"{service}-abc-123")], obj=target, why=why))


@pytest.mark.parametrize(
    "note",
    [
        "（Pod frontend-abc-123）",
        "（Pod cartservice-private-pod, cartservice-other）",
        "（cartservice-private-pod)",
        "（Pod cartservice-private-pod 容器）",
        "（Pod cartservice-private-pod）注",
        "（Pod cartservice）",
    ],
)
def test_parenthetical_replica_requires_strict_agreement(note):
    assert not inspect(record([page(omitted=2)], obj="boutique/Deployment/cartservice" + note))


def test_reason_and_parenthetical_replica_must_agree():
    obj = f"boutique/Deployment/cartservice（Pod {POD}）"
    assert not inspect(record([page(omitted=2)], obj=obj, why="cartservice-other 日志无错误"))
    assert inspect(record([page(omitted=2)], obj=obj, why="无错误日志，Pod 无重启"))


def test_visible_text_in_another_response_cannot_identify_unseen_rows():
    partial = page("seen", omitted=1)
    full = page("earlier", "seen", start_time=-120)
    for raw in (record([partial], [full]), record([full], [partial]), record([partial, full])):
        (entry,) = inspect(raw)["items"][0]["pages"]
        assert entry["omitted"] == 1 and "comparison" not in entry
    assert inspect(record([page("seen", filter="needle", total=2)], [full]))
    assert not inspect(record([page()]))


def test_specific_replica_in_the_reason_limits_the_scope_without_repeating_the_name():
    raw = record([page(omitted=1), page(omitted=5, pod_name="cartservice-another")], why=POD + " 日志无错误")
    view = inspect(raw)
    assert [p["call"] for p in view["items"][0]["pages"]] == [1]
    assert POD not in log_coverage.markdown(view) + json.dumps(view)


@pytest.mark.parametrize(
    "extra",
    [
        page("earlier", "seen", pod_name="cartservice-another"),
        page("earlier", "seen", container_name="log-shipper"),
        page("earlier", "seen", namespace="other"),
        page("earlier", "seen", previous=True),
        page("earlier", "seen", start_time=-10),
        page("earlier", "different"),
        page("seen"),
    ],
)
def test_another_scope_or_a_smaller_display_does_not_recover_the_missing_page(extra):
    raw = record([page("seen", omitted=1)], [extra], obj="boutique/Pod/" + POD)
    refs = inspect(raw)["items"][0]["pages"]
    assert [r["call"] for r in refs] == [1]


def test_fixed_query_needs_full_window_and_line_multiplicity():
    start = "2026-01-01T00:00:00Z"
    end = "2026-01-01T00:01:00Z"
    partial = page("a", "a", omitted=1, start_time=start, end_time=end)
    full = page("a", "a", "b", start_time=start, end_time=end)
    # Matching the visible multiplicity and fixed interval is insufficient.
    assert inspect(record([partial], [full]))
    late = page("a", "a", "b", start_time="2026-01-01T00:00:00.000000001Z", end_time=end)
    assert inspect(record([partial], [late]))
    missing_copy = page("a", "x", "b", start_time=start, end_time=end)
    assert inspect(record([partial], [missing_copy]))


@pytest.mark.parametrize(
    "bad",
    [
        page(total=20),
        page(omitted=2, total=1),
        page(omitted=3, limit=0),
        page(omitted=3, filter="null"),
        page(omitted=3, all_containers=True),
        page(omitted=3, namespace="other"),
        page(omitted=3, container_name="other"),
        page(omitted=3, previous_logs=True),
    ],
)
def test_unknown_filters_or_unsupported_scopes_cannot_supply_evidence(bad):
    assert not inspect(record([bad]))


@pytest.mark.parametrize("limit", [True, -1, 1.5, [], {}, "1.5", "1x", pytest.param("9" * 5000, id="huge")])
def test_invalid_limits_are_neither_evidence_nor_supplements(limit):
    malformed = page(omitted=3, limit=limit)
    assert not inspect(record([malformed]))
    assert inspect(record([page("seen", omitted=1)], [page("seen", "a", limit=limit)]))


def test_contradictory_container_in_the_footer_disqualifies_a_page():
    params, text = page(omitted=2, container_name="server")
    assert inspect(record([(params, text)]))
    assert not inspect(record([(params, text.replace("- Pod:", "- Container: other\n- Pod:"))]))


@pytest.mark.parametrize(
    "old,new",
    [
        ("latest 1", "latest 2"),
        ("1 omitted", "11 omitted"),
        ("of 2", "of 1,02"),
        ("- Pod: " + POD, "- Pod: frontend-abc"),
        ("Display:", "Display: bad\nDisplay:"),
        (
            "Total logs found before filtering: 2",
            "Total logs found before filtering: 2\nTotal logs found before filtering: 2",
        ),
        ("LOG QUERY METADATA", "OTHER"),
    ],
)
def test_malformed_or_conflicting_visible_metadata_is_never_repaired_from_hidden_payload(old, new):
    params, good = page(omitted=1)
    raw = record([(params, good.replace(old, new))])
    raw["tool_calls"][0]["result"]["data"] = good
    assert inspect(raw) is None


def test_final_decision_and_visible_calls_must_agree():
    raw = record([page(omitted=5)])
    trace = review(raw)
    trace["events"][0]["visible_from"] += 1
    assert not log_coverage.inspect(raw, trace)
    raw["messages"][-1]["content"] = "different"
    assert not inspect(raw)
    assert log_coverage.markdown(None) == ""


def test_successful_page_with_literal_exclude_still_has_visible_omissions(tmp_path):
    from scripts.trajectory_review import prepare
    from triage.reviewer import packet

    raw = record([page(omitted=77, total=104, exclude_filter="null")])
    source, out = tmp_path / "FL97-r1.json", tmp_path / "review"
    source.write_text(json.dumps(raw), encoding="utf8")
    summary = prepare(source, out)
    assert summary["coverage_notes"] == 1 and summary["baseline_edits"] == 0
    text = (out / "local/coverage.md").read_text(encoding="utf8")
    assert "省略 77 行" in text and "排除条件为字符串 null" in text
    assert PRIVATE not in text and POD not in text
    [p] = (out / "packets").glob("*.json")
    assert json.loads(p.read_bytes()) == packet(review(raw), p.stem)
    view = json.loads((out / "local" / p.stem / "coverage.json").read_bytes())
    assert view["items"][0]["pages"][0]["literal_exclude"]
    assert json.loads(source.read_bytes()) == raw
