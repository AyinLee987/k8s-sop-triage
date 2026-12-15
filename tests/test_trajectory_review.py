"""Regression suite for tool chronology, semantic scope and blinded replay."""

import copy
import json
from collections import Counter
from pathlib import Path

import pytest

from scripts.trajectory_review import prepare, reconcile, sources
from triage.reviewer import candidate, markdown, packet, propose, validate
from triage.trajectory import parse_report, review

ROOT = Path(__file__).resolve().parents[1]
LEARN = ROOT / "results/holmes_batch/v4-learn-S0"
SECRET = "private-value-should-not-survive"


def record(name="FL04-r2"):
    return json.loads((LEARN / f"{name}.json").read_bytes())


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


def test_learning_traces_use_actual_calls_only_and_leave_original_intact():
    raw = record()
    saved = copy.deepcopy(raw)
    task = packet(review(raw), "ticket")
    changes = propose(task)
    assert len(changes["edits"]) == 1
    edit = changes["edits"][0]
    assert edit["decision"] == "qualify" and edit["calls"] == [6, 7, 14, 33]
    report = candidate(raw, task, changes)
    assert raw == saved
    assert report["state"] == "proposed"
    before = parse_report(raw)["root_causes"]
    after = report["suggested_answer"]["root_causes"]
    assert len(before) == len(after) == 3
    assert before[0] == after[0] and before[2] == after[2]
    assert after[1]["mechanism"] == "unknown" and after[1]["confidence"] == "low"
    assert task["trace"]["events"][32]["window_s"] == 45


@pytest.mark.parametrize("change", ["stale", "unrelated", "duplicate", "unknown", "unbound", "empty", "bool"])
def test_reviewer_cannot_invent_causes_or_evidence(change):
    task = packet(review(record()), "ticket")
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


def test_learn_and_alert_ingestion():
    views = [review(json.loads(p.read_bytes())) for p in LEARN.glob("FL??-r?.json")]
    assert len(views) == 24 and sum(v["turns"] for v in views) == 475
    assert sum(len(v["events"]) for v in views) == 898
    flags = Counter(f["code"] for v in views for f in v["findings"])
    assert not flags["incomplete_trace"] and flags["malformed_report"] == 2
    incident = ROOT / "results/alert_triage/sop-lab-3/20261209-015248-BoutiqueSlowRequests/incident.json"
    alert = review(json.loads(incident.read_bytes()))
    assert len(alert["events"]) == 36 and alert["state"] == "review"


def test_cli_blinding_and_local_reconciliation(tmp_path):
    src, out, replies = tmp_path / "FL04-r2.json", tmp_path / "out", tmp_path / "replies"
    src.write_bytes((LEARN / src.name).read_bytes())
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
    assert visible["events"][0]["retry_call"] == 2 and visible["events"][1]["signals"] == []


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
    ],
)
def test_denials_and_tentative_attributions_are_not_editable(cause):
    raw = record()
    revise_answer(raw, lambda a: a["root_causes"][1].update(cause=cause))
    task = packet(review(raw), "ticket")
    assert not propose(task)["edits"]
    assert all(f["action"] == "check" for f in task["trace"]["findings"])


@pytest.mark.parametrize("target", ["cartservice, paymentservice", "boutique/Pod/cartservice-not-this-pod"])
def test_never_replace_multi_service_claim_or_join_different_pods(target):
    raw = record()
    revise_answer(raw, lambda a: a["root_causes"][1].update(object=target))
    assert not propose(packet(review(raw), "ticket"))["edits"]


@pytest.mark.parametrize("field", ["namespace", "pod_name", "start_time"])
def test_relevant_activity_must_be_from_same_pod_and_adequate_window(field):
    raw = record()
    ids = {raw["tool_calls"][n - 1]["tool_call_id"] for n in (7, 14)}
    for msg in raw["messages"]:
        for req in msg.get("tool_calls") or []:
            if req["id"] in ids:
                args = json.loads(req["function"]["arguments"])
                args[field] = {"namespace": "other", "pod_name": "cartservice-replica", "start_time": "-1"}[
                    field
                ]
                req["function"]["arguments"] = json.dumps(args)
    assert not propose(packet(review(raw), "ticket"))["edits"]


def test_contradictory_or_blank_last_decision_cannot_reuse_old_diagnosis():
    raw = record()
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
