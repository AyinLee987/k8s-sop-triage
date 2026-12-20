"""Regression suite for tool chronology, semantic scope and blinded replay."""

import copy
import json
from collections import Counter
from pathlib import Path

import pytest

from scripts.pod_metrics import table
from scripts.trajectory_cost import FILES
from scripts.trajectory_review import prepare, reconcile, sources
from triage.reviewer import candidate, markdown, packet, propose, validate
from triage.trajectory import parse_report, review

ROOT = Path(__file__).resolve().parents[1]
LEARN = ROOT / "results/holmes_batch/v4-learn-S0"
SECRET = "private-value-should-not-survive"
POD = "cartservice-abcdef-12345"


def record(name="FL04-r2"):
    return json.loads((LEARN / f"{name}.json").read_bytes())


def metric(hit=9, *, window=15, requested=15, age=3600, namespace="boutique", pod=POD):
    """Render made-up counters with the actual local table formatter, without scraping."""
    def sample(periods, throttled, stamp):
        return {pod: {
            "container_cpu_cfs_periods_total": (periods, stamp),
            "container_cpu_cfs_throttled_periods_total": (throttled, stamp),
        }}

    pods = [{"name": pod, "age_s": age, "cpu_limit_m": 500, "mem_limit_mi": 256}]
    # Exercise the previous tool release used by the archived review protocol.
    body = table(pods, sample(10, 2, 1000), sample(20, hit + 2, 1000 + window * 1000), window, legacy_window=True)
    args = {} if requested is None else {"window_seconds": requested}
    return "boutique_pod_metrics", args, f"命名空间 {namespace} 各 Pod 的资源指标\n\n{body}"


def sidecar_log(body="collector busy", **changes):
    params = {"namespace": "boutique", "pod_name": POD, "container_name": "log-shipper", "start_time": -60}
    return "fetch_pod_logs", {**params, **changes}, body


def sidecar_record(*steps, **changes):
    """Independent positive control shared by the local and isolated review protocol tests."""
    messages, calls = [], []
    for idx, (tool, params, body) in enumerate(steps or (metric(), sidecar_log()), 1):
        cid = f"synthetic-{idx}"
        req = {"id": cid, "function": {"name": tool, "arguments": json.dumps(params)}}
        messages.append({"role": "assistant", "tool_calls": [req]})
        messages.append({"role": "tool", "name": tool, "tool_call_id": cid, "content": body})
        calls.append({"tool_name": tool, "tool_call_id": cid, "result": {"status": "success"}})
    root = {"object": "cartservice", "mechanism": "cpu", "role": "secondary", "confidence": "medium",
            "cause": "边车被限流导致应用延迟", "alternatives": ["Pod 级聚合无法区分具体容器"]}
    answer = json.dumps({"root_causes": [
        {"object": "shippingservice", "mechanism": "app"},
        {**root, **changes},
        {"object": "currencyservice", "mechanism": "network"},
    ]}, ensure_ascii=False)
    messages.append({"role": "assistant", "content": answer})
    return {"messages": messages, "tool_calls": calls, "result": answer}


def trace():
    calls, messages = [], []
    for turn, statuses in enumerate([["no_data", "success"], ["error"], ["success"]]):
        req, resp = [], []
        for status in statuses:
            sid = str(len(calls))
            name = "fetch_pod_logs"
            p = {"pod_name": "cartservice-abcd", "namespace": "boutique", "filter": SECRET}
            req.append({"id": sid, "function": {"arguments": json.dumps(p), "name": name}})
            resp.append({"role": "tool", "name": name, "tool_call_id": sid, "content": SECRET})
            calls.append(
                {
                    "tool_name": name,
                    "tool_call_id": sid,
                    "result": {"status": status, "data": "collector busy " + SECRET},
                }
            )
        messages.append({"role": "assistant", "tool_calls": req})
        messages.extend(reversed(resp))
    messages.append({"role": "assistant", "content": json.dumps({"root_causes": []}, separators=(",", ":"))})
    return {"messages": messages, "tool_calls": calls, "result": '{"root_causes":[]}'}


def test_parallel_calls_returning_out_of_order_and_later_followup():
    data = trace()
    # Keep #2 mismatched to check that its hidden signal is never used.
    # The failed request #1 and its actual comparison #4 must be coherent.
    for index in (0, 3):
        data["tool_calls"][index]["result"]["data"] = SECRET
    v = review(data)
    assert v["state"] == "no_flags"
    assert [e["turn"] for e in v["events"]] == [1, 1, 2, 3]
    assert [e["visible_from"] for e in v["events"]] == [2, 2, 3, 4]
    assert v["events"][0]["follow_up"] == 4
    assert v["events"][2]["follow_up"] == 4
    assert v["events"][1]["signals"] == []  # Never mine the raw, unobserved result
    req = data["messages"][-3]["tool_calls"][0]["function"]
    req["arguments"] = req["arguments"].replace("abcd", "new-pod")
    assert review(data)["events"][0]["follow_up"] is None


@pytest.mark.parametrize(
    "bad", ["missing", "duplicate", "mismatch", "before", "final", "partial", "invalid_id"]
)
def test_incomplete_evidence_suppresses_any_edits(bad):
    data = trace()
    m = data["messages"]
    if bad == "missing":
        m.pop(1)
    if bad == "duplicate":
        data["tool_calls"][1]["tool_call_id"] = "0"
    if bad == "mismatch":
        m[1]["name"] = "fetch_skill"
    if bad == "before":
        m[0], m[1] = m[1], m[0]
    if bad == "final":
        m.pop()
    if bad == "partial":
        data["tool_calls"][0]["result"].pop("status")
    if bad == "invalid_id":
        m[1]["tool_call_id"] = {}
    task = packet(review(data), "ticket")
    assert task["trace"]["state"] == "abstain"
    assert propose(task)["edits"] == []


def test_blind_export_never_copies_untrusted_strings():
    data = trace()
    data.update(prompt=SECRET, before=SECRET, metadata={"truth": SECRET}, incident=SECRET, error=SECRET)
    data["result"] = json.dumps(
        {
            "root_causes": [
                {
                    "object": "cartservice " + SECRET,
                    "cause": SECRET,
                    "mechanism": SECRET,
                    "confidence": SECRET,
                    "role": SECRET,
                }
            ]
        }
    )
    for m in data["messages"]:
        m.update(reasoning_content=SECRET, provider_specific_fields=SECRET)
    v = review(data)
    assert SECRET not in json.dumps(v)
    assert v["state"] == "abstain"


def test_invalid_last_json_is_never_replaced_by_an_earlier_draft():
    fence = chr(96) * 3
    data = trace()
    data["result"] = f"{fence}json\n{data['result']}\n{fence}\n{fence}json\nBROKEN\n{fence}"
    data["answer"] = {"root_causes": []}
    assert parse_report(data) is None
    assert review(data)["state"] == "abstain"
    assert review({"record_only": True})["state"] == "record_only"


def test_review_uses_actual_calls_only_and_leaves_original_intact():
    raw = sidecar_record(metric(), metric(window=45, requested=45), sidecar_log())
    saved = copy.deepcopy(raw)
    task = packet(review(raw), "ticket")
    changes = propose(task)
    assert len(changes["edits"]) == 1
    edit = changes["edits"][0]
    assert edit["decision"] == "qualify" and edit["calls"] == [1, 2, 3]
    report = candidate(raw, task, changes)
    assert raw == saved
    assert report["state"] == "proposed"
    before = parse_report(raw)["root_causes"]
    after = report["suggested_answer"]["root_causes"]
    assert len(before) == len(after) == 3
    assert before[0] == after[0] and before[2] == after[2]
    assert after[1]["mechanism"] == "unknown" and after[1]["confidence"] == "low"
    assert task["trace"]["events"][1]["window_s"] == 45
    assert [m["throttled_periods"] for m in after[1]["observed_pod_limits"]] == [9, 9]


@pytest.mark.parametrize("change", ["stale", "unrelated", "duplicate", "unknown", "unbound", "empty", "bool"])
def test_reviewer_cannot_invent_causes_or_evidence(change):
    task = packet(review(sidecar_record()), "ticket")
    reply = propose(task)
    edit = reply["edits"][0]
    if change == "stale":
        reply["digest"] = "another"
    if change == "unrelated":
        edit["calls"] = [11]
    if change == "duplicate":
        reply["edits"].append(edit)
    if change == "unknown":
        edit["decision"] = "confirmed"
    if change == "unbound":
        edit["cause"] = "replace me"
    if change == "empty":
        edit["calls"] = []
    if change == "bool":
        edit["finding"] = True
    with pytest.raises(ValueError):
        validate(task, reply)


def log_trace(*turns):
    """Only synthetic calls. Never use a previous model's conclusions as the test oracle."""
    messages, calls = [], []
    for batch in turns:
        requests, results = [], []
        for status, args, body in batch:
            cid = str(len(calls))
            raw = args if isinstance(args, str) else json.dumps(args)
            fn = {"arguments": raw, "name": "fetch_pod_logs"}
            requests.append({"id": cid, "function": fn})
            results.append({"role": "tool", "tool_call_id": cid, "content": body})
            calls.append({"tool_name": "fetch_pod_logs", "tool_call_id": cid, "result": {"status": status}})
        messages.append({"role": "assistant", "tool_calls": requests})
        messages.extend(reversed(results))
    answer = json.dumps({
        "root_causes": [],
        "not_causes": [{"object": "shippingservice, currencyservice", "why": "日志无错误，Pod 正常"}],
        "unexplained": ["checkoutservice PlaceOrder→payment 耗时 370ms"],
    })
    messages.append({"role": "assistant", "content": answer})
    return {"tool_calls": calls, "messages": messages, "result": answer}


ARGS = {
    "namespace": "boutique", "pod_name": "shippingservice-x", "start_time": "-60", "end_time": None,
    "filter": None, "exclude_filter": None, "limit": 25,
}


def two_empty(**changes):
    call = ("no_data", {**ARGS, **changes}, "No logs")
    return log_trace([call], [call])


def test_reopening_one_exclusion_does_not_erase_neighbors():
    raw = two_empty()
    task = packet(review(raw), "ticket")
    findings = task["trace"]["findings"]
    idx = next(i for i, f in enumerate(findings) if f["calls"] == [1, 2])
    reply = {"digest": task["digest"], "edits": [{"finding": idx, "calls": [1, 2], "decision": "reopen"}]}
    report = candidate(raw, task, reply)["suggested_answer"]
    assert "currencyservice" in report["not_causes"][0]["object"]
    assert "shippingservice" not in report["not_causes"][0]["object"]
    assert report["root_causes"] == parse_report(raw)["root_causes"]


def test_learn_ingestion():
    views = [review(json.loads((LEARN / name).read_bytes())) for name in FILES]
    assert len(views) == 24 and sum(v["turns"] for v in views) == 475
    assert sum(len(v["events"]) for v in views) == 898
    flags = Counter(f["code"] for v in views for f in v["findings"])
    assert not flags["incomplete_trace"] and flags["malformed_report"] == 2
    assert flags["nonfinal_report"] == 2
    measurements = [e for v in views for e in v["events"] if e["tool"] == "boutique_pod_metrics"]
    assert len(measurements) == 36 and all(e["pod_cpu"] and e["window_s"] for e in measurements)
    assert all(f["action"] == "check" for v in views for f in v["findings"] if f["code"] == "pod_container_scope")


def test_alert_ingestion():
    incident = ROOT / "results/alert_triage/sop-lab-3/20261209-015248-BoutiqueSlowRequests/incident.json"
    alert = review(json.loads(incident.read_bytes()))
    # The recorded incident contains recommendations after the JSON. Keep
    # every tool call but do not present the preceding object as definitive.
    assert len(alert["events"]) == 36 and alert["state"] == "abstain"
    assert not alert["claims"]
    assert {f["code"] for f in alert["findings"]} >= {"nonfinal_report", "literal_log_parameter"}


def test_cli_blinding_and_local_reconciliation(tmp_path):
    src, out, replies = tmp_path / "FL04-r2.json", tmp_path / "out", tmp_path / "replies"
    src.write_text(json.dumps(sidecar_record()), encoding="utf8")
    replies.mkdir()
    assert prepare(src, out)["runs"] == 1
    with pytest.raises(FileExistsError):
        prepare(src, out)
    (exported,) = (out / "packets").iterdir()
    text = exported.read_text(encoding="utf8")
    assert "FL04" not in text and "reasoning_content" not in text and "prompt" not in text
    task = json.loads(text)
    (replies / exported.name).write_text(json.dumps(propose(task)), encoding="utf8")
    assert reconcile(src, out, replies, tmp_path / "results")["proposed"] == 1
    changed = json.loads(src.read_bytes())
    changed["ignored"] = True
    src.write_text(json.dumps(changed), encoding="utf8")
    with pytest.raises(ValueError, match="stale"):
        reconcile(src, out, replies, tmp_path / "changed")
    for name in ["FT01-r1.json", "FV01-r1.json", "grades.json"]:
        with pytest.raises(ValueError):
            sources(src.with_name(name))


def test_empty_logs_without_relevant_path_are_check_only():
    raw = two_empty()
    revise_answer(raw, lambda a: a.update(unexplained=["首页偶尔慢"]))
    other = review(raw)
    assert not other["gaps"]
    assert other["findings"] and all(f["action"] == "check" for f in other["findings"])


@pytest.mark.parametrize("field", ["filter", "exclude_filter", "start_time", "end_time"])
def test_literal_nulls_and_failed_queries_never_count_as_clean_empty_lookups(field):
    data = two_empty(**{field: "null"})
    trace = review(data)
    e = trace["events"][0]
    assert e["literal_null"] == [field]
    assert e["filtered"] == (field in ("filter", "exclude_filter"))
    assert e["open_end"] == (field != "end_time")
    if field == "start_time":
        assert e["start_s"] is None
    alerts = trace["findings"]
    assert sum(f["code"] == "literal_log_parameter" for f in alerts) == 2
    assert all(f["action"] == "check" for f in alerts)
    assert not propose(packet(trace, "ticket"))["edits"]
    for call in data["tool_calls"]:
        call["result"]["status"] = "error"
    assert all(f["action"] == "check" for f in review(data)["findings"])


def test_two_lookup_errors_are_not_two_empty_returns():
    failure = ("error", ARGS, "bad request")
    assert all(f["action"] == "check" for f in review(log_trace([failure], [failure]))["findings"])


def test_filtered_lookup_does_not_cover_an_unfiltered_gap_and_image_name_is_not_a_service():
    raw = log_trace([("no_data", ARGS, "empty")], [("success", {**ARGS, "filter": "null"}, "matched null")])
    revise_answer(raw, lambda a: a["not_causes"][0].update(object="shippingservice (image: loadgenerator)"))
    trace = review(raw)
    assert trace["claims"][0]["services"] == ["shippingservice"]
    assert [(f["code"], f["action"]) for f in trace["findings"]] == [("empty_logs_exclusion", "check")]


ZERO = ("Total logs found before filtering: 1,234\n\nFiltering Applied:\n"
        "  1. Include filter: 'null'\n     → Matched: 0 logs (0.0% of total)")


@pytest.mark.parametrize("fixed", [False, True])
def test_single_argument_null_contrast_is_timed_blind_and_never_editable(fixed):
    args = {**ARGS, "exclude_filter": SECRET}
    if fixed:
        args.update(start_time="2026-01-01T00:00:00Z", end_time="2026-01-01T00:01:00Z")
    raw = log_trace(
        [("no_data", {**args, "filter": "null"}, ZERO)],
        [("success", {**args, "limit": 60}, SECRET)],
        [("success", args, SECRET)],
    )
    trace = review(raw)
    ev = trace["events"][0]
    assert ev["follow_up"] == 2 and ev["retry_call"] == 3 and ev["retry_visible_from"] == 4
    assert ev["fixed_range"] is fixed and ev["before_zero_match"] == 1234
    assert SECRET not in json.dumps(trace)
    pretty = markdown(trace)
    assert "#1" in pretty and "#3" in pretty and "1234" in pretty and SECRET not in pretty
    assert ("起止时间固定" in pretty) == fixed
    task = packet(trace, "ticket")
    assert not propose(task)["edits"]
    idx = next(i for i, f in enumerate(trace["findings"]) if f["code"] == "log_parameter_retry")
    assert trace["findings"][idx]["calls"] == [1, 3]
    bad = {"digest": task["digest"], "edits": [{"finding": idx, "calls": [1, 3], "decision": "reopen"}]}
    with pytest.raises(ValueError, match="outside allowed scope"):
        validate(task, bad)


@pytest.mark.parametrize("other", [
    {"namespace": "elsewhere"}, {"pod_name": "shippingservice-replica"}, {"start_time": "-90"},
    {"end_time": "0"}, {"exclude_filter": "word"}, {"limit": 10}, {"extra": 42}, {"filter": ""},
])
def test_changed_parameters_prevent_a_contrast(other):
    raw = log_trace([("no_data", {**ARGS, "filter": "null"}, ZERO)], [("success", {**ARGS, **other}, "data")])
    assert "retry_call" not in review(raw)["events"][0]


def test_parallel_result_or_early_result_does_not_prove_the_bad_call_was_retried():
    failed = ("no_data", {**ARGS, "filter": "null"}, ZERO)
    good = ("success", ARGS, "data")
    for raw in (log_trace([failed, good]), log_trace([good], [failed])):
        assert all("retry_call" not in e for e in review(raw)["events"])


def test_a_parameter_echo_without_visible_logs_does_not_establish_a_successful_control():
    failed = ("no_data", {**ARGS, "filter": "null"}, ZERO)
    metadata = 'Params used for the tool call: {}\ntool_call_metadata={"tool":"collector busy"}'
    trace = review(log_trace([failed], [("success", ARGS, metadata)]))
    assert trace["state"] == "abstain" and "retry_call" not in trace["events"][0]
    assert trace["events"][1]["signals"] == []
    visible = review(log_trace([failed], [("success", ARGS, metadata + "a real line")]))
    # This header lacks both a matching identifier and a real argument echo.
    assert "retry_call" not in visible["events"][0] and visible["events"][1]["signals"] == []
    echoed = (
        f"Params used for the tool call: {json.dumps(ARGS)}. The tool call output follows on the next line.\n"
        'tool_call_metadata={"tool_name":"fetch_pod_logs","tool_call_id":"1"}\na real line'
    )
    linked = review(log_trace([failed], [("success", ARGS, echoed)]))
    assert linked["events"][0]["retry_call"] == 2 and linked["events"][1]["signals"] == []


@pytest.mark.parametrize("bad", ["{", '{"filter": "null", "filter": null}', "[]"])
def test_unparseable_arguments_are_localized_without_revealing_input(bad):
    trace = review(log_trace([("error", bad, SECRET)]))
    assert trace["findings"] == [
        {"code": "invalid_log_arguments", "claim": None, "calls": [1], "action": "check", "service": None}
    ]
    assert SECRET not in markdown(trace)
    assert not propose(packet(trace, "ticket"))["edits"]


def revise_answer(raw, change):
    answer = parse_report(raw)
    change(answer)
    raw["result"] = json.dumps(answer, ensure_ascii=False)
    raw["messages"][-1]["content"] = raw["result"]


@pytest.mark.parametrize(
    "cause",
    [
        "不能证明 sidecar 被限流导致应用异常",
        "无证据证明边车被限流拖慢业务",
        "log-shipper 被限流可能导致阻塞",
        "尚未排除边车被限流导致的等待",
        "我们检查了边车和 Pod 级指标，无法确认是谁被限流",
        "边车运行正常，主容器被限流导致请求变慢",
        "“边车被限流拖慢业务”这一结论有误，限流的是主容器",
        "也许边车被限流拖慢业务，仍需核实",
        "边车被限流导致应用延迟的说法有误",
    ],
)
def test_denials_and_tentative_attributions_are_not_editable(cause):
    raw = sidecar_record(cause=cause)
    task = packet(review(raw), "ticket")
    assert not propose(task)["edits"]
    assert all(f["action"] == "check" for f in task["trace"]["findings"])


@pytest.mark.parametrize("target", [
    "cartservice, paymentservice", "boutique/Pod/cartservice-not-this-pod", f"staging/Pod/{POD}",
])
def test_never_replace_multi_service_claim_or_join_different_pods(target):
    raw = sidecar_record(object=target)
    assert not propose(packet(review(raw), "ticket"))["edits"]


@pytest.mark.parametrize("field", ["namespace", "pod_name", "start_time"])
def test_relevant_activity_must_be_from_same_pod_and_adequate_window(field):
    changed = {"namespace": "other", "pod_name": "cartservice-replica", "start_time": "-1"}[field]
    raw = sidecar_record(metric(), sidecar_log(**{field: changed}))
    assert not propose(packet(review(raw), "ticket"))["edits"]


def assert_scope_check(raw):
    task = packet(review(raw), "ticket")
    findings = [f for f in task["trace"]["findings"] if f["code"] == "pod_container_scope"]
    assert len(findings) == 1 and findings[0]["action"] == "check"
    reply = propose(task)
    assert reply["edits"] == []
    assert candidate(raw, task, reply)["state"] == "unchanged"
    return task["trace"]


@pytest.mark.parametrize("cause", [
    "边车被限流拖慢业务", "log-shipper 被 CPU 限流，进而拖慢业务请求。", "sidecar 被限流导致应用延迟",
])
def test_only_direct_attribution_with_actual_container_uncertainty(cause):
    good = sidecar_record(cause=cause, object=f"boutique/Pod/{POD}")
    assert propose(packet(review(good), "ticket"))["edits"]
    assert_scope_check(sidecar_record(cause=cause, alternatives=["Pod 级指标缺少历史基线"]))
    assert_scope_check(sidecar_record(cause=cause, alternatives=["Pod 聚合无法区分网络和应用"]))
    assert_scope_check(sidecar_record(cause=cause, confidence="low"))


@pytest.mark.parametrize("log", [
    sidecar_log(container_name=None), sidecar_log(container_name="server"), sidecar_log(container="server"),
    sidecar_log(all_containers=True), sidecar_log(previous=True), sidecar_log(filter="collector busy"),
    sidecar_log("collector busy=false"), sidecar_log("not collector busy"),
    sidecar_log('{"message":"collector busy","container":"app"}'),
    sidecar_log("collector busy\ncollector busy: false"),
])
def test_mixed_or_negated_busy_signal_cannot_bind_a_sidecar(log):
    assert_scope_check(sidecar_record(metric(), log))


@pytest.mark.parametrize("requested,actual", [(15, 27), (1, 10), (None, 15)])
def test_use_visible_sampling_window_and_followup_direction(requested, actual):
    stats = metric(window=actual, requested=requested)
    short = assert_scope_check(sidecar_record(stats, sidecar_log(start_time=1 - actual)))
    assert short["events"][0]["window_s"] == actual
    assert short["events"][0]["requested_window_s"] == requested
    log = sidecar_log('{"message":"collector busy"}', start_time=-actual)
    assert propose(packet(review(sidecar_record(stats, log)), "ticket"))["edits"]
    assert_scope_check(sidecar_record(log, stats))
    assert_scope_check(sidecar_record(stats, sidecar_log("unrelated"), log))


@pytest.mark.parametrize("later", [
    metric(age=300), metric(age=None), metric(hit=0), metric(pod="cartservice-other"),
    metric(age=60, hit=0), metric(hit=19),
])
def test_all_visible_samples_include_counterevidence_and_possible_replacement(later):
    result = assert_scope_check(sidecar_record(metric(), later, sidecar_log()))
    assert result["findings"][0]["calls"] == [1, 2]


def test_do_not_carry_a_header_or_namespace_to_another_table():
    tool, args, good = metric()
    row = next(line for line in good.splitlines() if line.startswith(f"| {POD} "))
    other = row.replace(POD, "cartservice-other")
    for body in (
        good.replace("90%（9/10）", "0%（9/10）"),
        good.replace("被限流周期占比(窗口)", "被限流周期占比(启动以来)"),
        good.replace("窗口 = 最近约", "未知间隔"),
        good.replace(row, row + "\n" + other.replace("90%（9/10）", "-")),
        good.replace(row, row + "\n" + row),
        good.replace(row, "-") + "\n| 任务 | 状态 | 延迟 | 上限 | 进度 |\n" + row,
        good + "\n" + metric(namespace="elsewhere")[2],
        metric(namespace="elsewhere")[2],
    ):
        assert_scope_check(sidecar_record((tool, args, body), sidecar_log()))
    old = good.replace("窗口 = 最近约", "说明：窗口 = 最近约").replace(" 秒。", " 秒；")
    assert propose(packet(review(sidecar_record((tool, args, old), sidecar_log())), "ticket"))["edits"]


def test_contradictory_or_blank_last_decision_cannot_reuse_old_diagnosis():
    raw = sidecar_record()
    raw["messages"][-1]["content"] = '{"root_causes":[]}'
    assert review(raw)["state"] == "abstain"
    raw["messages"][-1]["content"] = ""
    assert review(raw)["state"] == "abstain"
    raw["answer"] = parse_report(raw)
    raw["result"] = "   "
    assert parse_report(raw) is None


def test_no_reopen_on_post_payment_latency_or_independent_measurement():
    raw = two_empty()
    revise_answer(raw, lambda a: a.update(unexplained=["checkoutservice PlaceOrder 在 payment 之后耗时 400ms"]))
    assert not review(raw)["gaps"]
    raw = two_empty()
    revise_answer(raw, lambda a: a["not_causes"][0].update(why="无错误日志，RPC 实际耗时 1ms，正常"))
    assert all(f["action"] != "reopen" for f in review(raw)["findings"])
    other = review(record("FL07-r2"))
    assert all(f["action"] == "check" for f in other["findings"])


def test_duplicate_conclusion_fields_abstain():
    raw = trace()
    raw["messages"][-1]["content"] = raw["result"] = '{"root_causes":[],"root_causes":[]}'
    assert parse_report(raw) is None
    assert review(raw)["state"] == "abstain"
