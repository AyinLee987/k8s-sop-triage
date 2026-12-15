"""Reporting an error is compatible with ruling it out as the main latency explanation."""

import copy
import json
from statistics import median

import pytest

from scripts.trajectory_review import prepare
from triage import remediate
from triage.symptom_scope import MARKER, inspect, markdown, monitor
from triage.trajectory import review


def fixture(card=True):
    counters = {
        "seconds": 150,
        "requests": 30,
        "slow_180ms": 14,
        "share_slow": 14 / 30,
        "p50_ms": 101,
        "p90_ms": 502,
        "p99_ms": 899,
        "http_500": int(card),
        "checkout_p50_ms": 482,
        "checkout_attempts": 8,
        "checkout_failed": int(card),
        "card_rejected": int(card),
    }
    statement = (
        "解释 1 个 HTTP 500；对延迟贡献为 0%" if card else "说明监控窗口之外的 4 个 /cart 500；对下单延迟贡献 0"
    )
    body = {
        "root_causes": [
            {"object": "example", "role": "primary"},
            {
                "object": "checkoutservice",
                "cause": "支付拒收 visa_electron 卡种" if card else "实例切换",
                "role": "secondary",
                "explains": statement,
            },
        ]
    }
    message = "用户反馈：页面变慢，没有报错。\n" + MARKER + remediate.describe(counters, checkout=True)
    record = {"messages": [{"role": "user", "content": message}], "result": json.dumps(body)}
    event = {
        "tool": "fetch_pod_logs",
        "status": "success",
        "call": 1,
        "visible_from": 2,
        "service": "frontend",
        "boutique": True,
    }
    trace = {"state": "review", "events": [event], "turns": 3}
    evidence = {
        "call": 1,
        "visible_from": 2,
        "path": "/cart/checkout" if card else "/cart",
        "count": 1 if card else 4,
        "kind": "card_rejection" if card else "http_500_burst",
        "span_ms": int(not card),
    }
    return record, trace, [evidence]


def decision(card=True):
    # Other suites use fixture() to splice just the initial user message.
    record, trace, evidence = fixture(card)
    record["messages"].append({"role": "assistant", "content": record["result"]})
    return record, trace, evidence


@pytest.mark.parametrize("card", [True, False])
def test_local_grouping_preserves_every_claim_and_distinguishes_request_sets(card):
    args = decision(card)
    copy_args = copy.deepcopy(args)
    view = inspect(*args)
    assert args == copy_args
    assert view["measurement"]["slow_outside_checkout_min"] == 6
    assert view["measurement"]["slow_without_http_5xx_min"] == 14 - int(card)
    assert view["measurement"]["slow_checkout_not_failed_min"] == 4 - int(card)
    assert view["separate"] == [{"claim": "root_causes.1", **args[2][0]}]
    text = markdown(view)
    assert "不能相加" in text and "#1" in text and "贡献为零" in text


@pytest.mark.parametrize(
    "new",
    [
        "可能解释 1 个 HTTP 500；对延迟贡献为 0%",
        "解释 1 个 HTTP 500；对延迟贡献为 0.1%",
        "解释 1 个 HTTP 500；对延迟贡献 0 到 10%",
        "解释 1 个 HTTP 500；对延迟贡献为 0% 只是下限",
        "解释下单失败；对延迟贡献为 0%",
        "解释 11 个 HTTP 500；对延迟贡献为 0%",
        "解释 1 个 HTTP 500；对耗时贡献未知",
        "解释 1 个 HTTP 500；对延迟贡献 0 毫秒可能不成立",
    ],
)
def test_no_guessing_about_other_language_or_nonzero_effect(new):
    record, t, obs = decision()
    answer = json.loads(record["result"])
    answer["root_causes"][1]["explains"] = new
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert inspect(record, t, obs)["separate"] == []


@pytest.mark.parametrize(
    "case",
    [
        "no_primary",
        "failed_orders",
        "no_claim",
        "abstain",
        "future",
        "wrong_time",
        "wrong_service",
        "filtered_count",
        "underdetermined",
        "no_tool",
        "extra_page",
    ],
)
def test_abstain_on_conflicting_targets_or_incomplete_links(case):
    record, t, obs = decision(False)
    answer = json.loads(record["result"])
    message = record["messages"][0]
    if case == "no_primary":
        answer["root_causes"][0]["role"] = "secondary"
    elif case == "failed_orders":
        message["content"] = message["content"].replace("没有报错", "下单失败")
    elif case == "no_claim":
        answer["root_causes"][1]["role"] = "primary"
    elif case == "abstain":
        t["state"] = "abstain"
    elif case == "future":
        t["turns"] = 1
    elif case == "wrong_time":
        obs[0]["visible_from"] = 3
    elif case == "wrong_service":
        t["events"][0]["service"] = "cartservice"
    elif case == "filtered_count":
        obs[0]["count"] = 3
    elif case == "underdetermined":
        message["content"] = message["content"].replace("482 毫秒", "180 毫秒")
    elif case == "no_tool":
        obs.clear()
    else:
        obs *= 2
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert not inspect(record, t, obs)["separate"]


def test_monitor_ignores_hidden_measurements_and_rejects_duplicate_or_impossible_values():
    record, _, _ = fixture()
    user = record["messages"][0]
    record["before"] = {"http_500": 1000}
    record["prompt"] = user["content"]
    record["messages"] += [{"role": "assistant"}, {"role": "tool", "content": user["content"]}]
    assert monitor(record)["http_5xx"] == 1
    record["messages"].insert(0, user)
    assert monitor(record) is None
    record["messages"].pop(0)
    user["content"] = user["content"].replace("下单 8 次", "下单 31 次")
    assert monitor(record) is None


def test_checkout_bound_is_conservative_under_both_historical_and_current_median():
    record, *_ = fixture()
    template = record["messages"][0]["content"]
    for count in range(1, 10):
        for nslow in range(count + 1):
            values = [12] * (count - nslow) + [288] * nslow
            for p50 in (median(values), values[count // 2]):
                for failures in range(count + 1):
                    record["messages"][0]["content"] = (
                        template.replace("482 毫秒", f"{p50} 毫秒")
                        .replace("下单 8 次", f"下单 {count} 次")
                        .replace("失败 1 次", f"失败 {failures} 次")
                        .replace("（其中 1 次是支付服务拒收卡种，返回 400：只接受 VISA 或 MasterCard）", "")
                        .replace("返回 500 的请求 1 个", f"返回 500 的请求 {failures} 个")
                    )
                    lower = monitor(record)["slow_checkout_not_failed_min"]
                    assert 0 <= lower <= max(0, nslow - failures)


def test_unrelated_connection_refused_never_proves_a_burst(tmp_path):
    from test_trajectory_review import sidecar_record

    base = fixture(False)[0]
    data = json.loads(base["result"])
    data["root_causes"][1]["cause"] = "滚动更新期间 4 个 /cart 请求在同一毫秒失败"
    result = json.dumps(data)

    def incident(body):
        raw = sidecar_record(("fetch_pod_logs", {"namespace": "boutique", "pod_name": "frontend-1"}, body))
        raw["messages"].insert(0, base["messages"][0])
        raw["messages"][-1]["content"] = raw["result"] = result
        return raw

    unrelated = "connection refused"
    assert review(incident(unrelated))["findings"][0]["calls"] == []
    rows = [
        json.dumps(
            {
                "message": "request complete",
                "timestamp": f"2024-01-01T00:00:00.100{i}Z",
                "http.req.id": f"test-id-{i}",
                "http.req.method": "GET",
                "http.req.path": "/cart",
                "session": f"private-session-{i}",
                "http.resp.status": 500,
                "http.resp.took_ms": 1550,
            }
        )
        for i in range(4)
    ]
    record = incident("\n".join([unrelated, *rows]))
    assert review(record)["findings"][0]["calls"] == [1]
    path = tmp_path / "trace.json"
    original = json.dumps(record)
    path.write_text(original, encoding="utf8")
    out = tmp_path / "batch"
    summary = prepare(path, out)
    assert summary["scope_notes"] == 1 and summary["baseline_edits"] == 0
    assert path.read_text(encoding="utf8") == original
    note = (out / "local/scope.md").read_text(encoding="utf8")
    assert "4 个 /cart" in note and "private-session" not in note and "test-id-" not in note
    (packet,) = (out / "packets").iterdir()
    public = packet.read_text(encoding="utf8")
    assert not any(x in public for x in ("private-session", "test-id-", "http_500_burst", "measurement"))
    candidate = json.loads((out / "local" / packet.stem / "candidate.json").read_bytes())
    assert candidate["state"] == "unchanged" and candidate["suggested_answer"] is None


@pytest.mark.parametrize(
    "complaint",
    [
        "页面变慢，没有报错。\n另有用户下单失败。",
        "页面变慢，没有报错，但有用户反映付款不成功。",
        "页面变慢，并非没有报错。",
        "页面并没有变慢，但没有报错。",
        "页面变慢，没有报错。用户反馈：支付被拒。",
    ],
)
def test_ambiguous_complaint_does_not_separate_an_error(complaint):
    record, t, observations = decision()
    record["messages"][0]["content"] = record["messages"][0]["content"].replace(
        "页面变慢，没有报错。", complaint
    )
    assert not inspect(record, t, observations)["separate"]


@pytest.mark.parametrize(
    "changes",
    [
        {"explains": "不能解释 1 个 HTTP 500；对延迟贡献为 0%"},
        {"explains": "解释不了 1 个 HTTP 500；对延迟贡献为 0%"},
        {"explains": "解释 1.1 个 HTTP 500；对延迟贡献为 0%"},
        {"cause": "拒收 visa_electron 只是备选，无法确定本次是否拒收"},
        {"cause": "并没有拒收 visa_electron 卡种"},
        {"alternatives": ["仍可能导致用户延迟"]},
        {"confidence": "low"},
        {"object": "cartservice"},
    ],
)
def test_ambiguous_card_attribution_is_not_an_affirmative_claim(changes):
    record, t, observations = decision()
    answer = json.loads(record["result"])
    answer["root_causes"][1].update(changes)
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert not inspect(record, t, observations)["separate"]


@pytest.mark.parametrize(
    "explanation",
    [
        "说明监控窗口外的 4 个 /cart 500 毫秒",
        "说明监控窗口外的 4 个 /cart 500 ms",
        "说明监控窗口外的 4 个 /cart-session HTTP 500",
        "说明监控窗口外发生部署，窗口内的 4 个 /cart 500",
        "否认监控窗口外的 4 个 /cart 500",
    ],
)
def test_outside_window_must_modify_the_same_status_phrase(explanation):
    record, t, observations = decision(False)
    answer = json.loads(record["result"])
    answer["root_causes"][1]["explains"] = explanation + "；对下单延迟贡献 0"
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert not inspect(record, t, observations)["separate"]


def test_parenthetical_outside_statement_is_accepted_even_with_an_alternative_mechanism():
    record, t, observations = decision(False)
    answer = json.loads(record["result"])
    answer["root_causes"][1].update(
        explains="仅解释那 4 个 /cart 500（占全部请求 0.2%，且在用户监控窗口之外）；对下单 220ms 延迟贡献 0",
        alternatives=[{"why_not_ruled_out": "也可能是路由切换期间的传播延迟"}],
    )
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert len(inspect(record, t, observations)["separate"]) == 1


def test_duplicate_claims_and_blank_primary_are_not_eligible():
    record, t, observations = decision()
    answer = json.loads(record["result"])
    claims = answer["root_causes"]
    claims.append(claims[1])
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert not inspect(record, t, observations)["separate"]
    claims.pop()
    claims[0]["object"] = " "
    record["result"] = record["messages"][-1]["content"] = json.dumps(answer)
    assert not inspect(record, t, observations)["separate"]


def test_summary_cannot_hide_checkout_5xx_as_non_failures():
    record, *_ = fixture(False)
    first = record["messages"][0]
    first["content"] = (
        first["content"]
        .replace("下单 8 次", "下单 28 次")
        .replace("返回 500 的请求 0 个", "返回 500 的请求 2 个")
    )
    assert monitor(record)["http_5xx"] == 2
    first["content"] = first["content"].replace("返回 500 的请求 2 个", "返回 500 的请求 3 个")
    assert monitor(record) is None
