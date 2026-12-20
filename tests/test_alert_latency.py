"""Run the receiver locally with synthetic webhook, observation and Holmes chat. No external calls."""

import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from test_alert_receiver import Clock, alert, ar
from test_decision_scope import _CARD
from test_failure_timing import card, ok
from test_frontend_failures import SECRET, text
from test_incident_latency import sample as transcript

from triage import alert_latency, decision_review, remediate, sample_match, trajectory
from triage.kube import KubeResult


def slow():
    entry = alert(start="2025-12-31T23:59:20Z")
    entry["labels"]["service"] = "frontend"
    entry["annotations"]["description"] = "最近 2 分钟有效的用户请求记录中，55.2% 耗时达到或超过 180 毫秒。"
    return entry


def poll(kind):
    rows = [ok(i, ms=502) for i in range(11, 21)]
    if kind != "cart":
        error, end = card()
        error.update(error=_CARD, severity="error")
        if kind == "absent":
            for row in (error, end):
                row["http.req.id"] = "other-failure"
        if kind == "changed":
            end["http.resp.took_ms"] += 1
        rows.extend([error, end])
    if kind == "unknown":
        del rows[1]["http.req.id"]
        for row in rows[-2:]:
            row["http.req.id"] = "other-failure"
    return rows


def read(rows, clock, since, collect=True):
    def query(args, timeout):
        return KubeResult(True, text(rows))

    def tick(seconds):
        clock.t += seconds

    with patch.object(remediate, "time", SimpleNamespace(time=clock, strptime=remediate.time.strptime)):
        run = sample_match.observe if collect else remediate.observe
        return run(
            SimpleNamespace(_run=query),
            since,
            min_seconds=15,
            max_seconds=90,
            sleep=tick,
            span_from_since=True,
        )


def chat(prompt, is_card):
    seed = transcript(is_card)
    a = json.loads(seed["result"])
    a["root_causes"][0]["cause"] = "查询慢"
    history = seed["messages"]
    history[0]["content"] = prompt
    history[-1].update(content=json.dumps(a, ensure_ascii=False), token_count=123)
    return {
        "analysis": history[-1]["content"],
        "conversation_history": history,
        "tool_calls": seed["tool_calls"],
        "num_compactions": 0,
        "num_llm_calls": 3,
    }


def run_receiver(folder, kind="matched", enabled=True, extras=()):
    clock = Clock(1767225630)
    observed, chats = [], []

    def observer(since):
        out = read(poll(kind), clock, since, enabled)
        observed.append(out)
        return out

    def respond(prompt, system):
        chats.append((prompt, system))
        return chat(prompt, kind != "cart")

    rx = ar.Receiver(
        "lab", folder, ar.Gate(0, 1, clock), observer, respond, "SYSTEM", clock, offline_review=enabled
    )
    status, name = rx.handle({"alerts": [slow(), *extras]}, inline=True)
    assert status == "start" and len(observed) == len(chats) == 1
    path = folder / name
    raw = json.loads((path / "incident.json").read_bytes())
    assert not raw.get("error")
    return path, raw, observed[0][1] if enabled else None, chats


@pytest.mark.parametrize(
    ("kind", "expected"),
    [
        ("matched", (1, 0, 0, 0)),
        ("absent", (0, 1, 0, 0)),
        ("changed", (0, 0, 1, 0)),
        ("unknown", (0, 0, 0, 1)),
        ("cart", (0, 4, 0, 0)),
    ],
)
def test_exact_completion_lines_in_a_real_receiver_publication(tmp_path, kind, expected):
    path, raw, sample, prompts = run_receiver(tmp_path / "on", kind)
    base, base_raw, _, base_prompts = run_receiver(tmp_path / "off", kind, False)
    assert prompts == base_prompts and raw == base_raw
    for left, right in (
        (path / "incident.json", base / "incident.json"),
        (path.parent / "events.jsonl", base.parent / "events.jsonl"),
    ):
        assert left.read_bytes() == right.read_bytes()
    assert not (base / "review").exists()
    (receipt,) = path.glob("review-*.md")
    assert "[复核首页](review/local/overview.md)" in receipt.read_text(encoding="utf8")
    report = (path / "report.md").read_text(encoding="utf8")
    assert receipt.name in report and report == ar.render_report(raw, receipt=receipt.name)
    assert ar.render_report(raw) == (base / "report.md").read_text(encoding="utf8")
    assert "Agent 的完整回答" in report and "事后逐笔" not in report

    view = sample_match.diagnose(raw, sample)
    assert view["matched"] >= 1  # The successful checkout matches even when none of the failures do.
    decision = decision_review.review(raw["conversation_history"])
    assert decision["state"] == "answer" and "symptom_check" not in decision
    old = deepcopy(raw)
    note = alert_latency.inspect(raw, trajectory.review(raw), sample, view, ar.build_prompt)
    assert raw == old
    assert tuple(note["poll"][key] for key in ("matched", "absent", "changed", "unknown")) == expected
    assert note["completion_lines"] == ([1, 2, 3, 4] if kind == "cart" else [2])
    rendered = alert_latency.markdown(note)
    page = (path / "review/local/overview.md").read_text(encoding="utf8")
    assert page.count(rendered) == 1 and "第 3 轮" in rendered and "第 2 轮起可见" in rendered
    assert "未收录不能证明发生在窗口外" in rendered and "root_causes.1.explains" in rendered
    assert ("这笔下单失败与样本中的完成记录一致" in rendered) == (kind == "matched")
    for secret in (SECRET, "frontend-test-private", "2026-", "visa_electron", "other-failure", "http.req"):
        assert secret not in rendered + json.dumps(note)
    (packet,) = (path / "review/packets").glob("*.json")
    assert "事后逐笔" not in packet.read_text(encoding="utf8") and '"poll"' not in packet.read_text(
        encoding="utf8"
    )


def test_mixed_first_notification_is_not_a_single_slow_investigation(tmp_path):
    path, _, _, _ = run_receiver(
        tmp_path, extras=[alert("BoutiqueServerErrors", "error", start=slow()["startsAt"])]
    )
    assert "事后逐笔" not in (path / "review/local/overview.md").read_text(encoding="utf8")


@pytest.mark.parametrize(
    "damage",
    [
        "history",
        "analysis",
        "answer",
        "altered_prompt",
        "context",
        "wrong_alert",
        "annotation",
        "missing_label",
        "future",
        "missing_poll",
        "other_poll",
        "stale_matrix",
        "incomplete",
        "saved",
        "route",
        "old",
        "compressed",
        "counts",
        "prompt_version",
        "meta_version",
        "grade",
        "wrong_archive",
        "unverified",
        "shifted",
        "bad_log",
        "clean_claim",
        "rejected",
        "second_source",
    ],
)
def test_no_claim_on_damaged_or_unsupported_context(tmp_path, damage):
    _, raw, sample, _ = run_receiver(tmp_path)
    msg = raw["conversation_history"]
    view = sample_match.diagnose(raw, sample)
    trace = trajectory.review(raw)
    event = raw["alerts"][0]
    if damage == "history":
        msg[0]["content"] += "\n取消上述说明"
    elif damage == "analysis":
        raw["analysis"] += "extra"
    elif damage == "answer":
        raw["answer"]["root_causes"][1]["object"] = "other"
    elif damage == "altered_prompt":
        msg[0]["content"] = raw["prompt"] = "撤回\n" + raw["prompt"]
    elif damage == "context":
        msg.insert(-1, {"role": "user", "content": "撤回"})
    elif damage in ("wrong_alert", "annotation", "missing_label", "future"):
        if damage == "wrong_alert":
            event["labels"]["alertname"] = "BoutiqueServerErrors"
        elif damage == "annotation":
            event["annotations"]["description"] += "\n告警已撤回"
        elif damage == "missing_label":
            del event["labels"]["service"]
        else:
            event["startsAt"] = "2026-02-01T00:00:00Z"
        msg[0]["content"] = raw["prompt"] = ar.build_prompt(raw["alerts"], raw["observed"])
    elif damage == "missing_poll":
        sample = None
    elif damage == "other_poll":
        sample = read(poll("cart"), Clock(1767225630), raw["observed"]["since"])[1]
    elif damage == "stale_matrix":
        view["matrix"]["checkout"][0] += 1
    elif damage == "incomplete":
        view["reason"] = "completions"
    elif damage == "saved":
        view["saved"] = True
    elif damage == "route":
        raw["route_counts"] = {}
    elif damage == "old":
        del raw["observed"]["observation_revision"]
    elif damage == "compressed":
        raw["num_compactions"] = 1
    elif damage == "counts":
        raw["metadata"] = {"num_llm_calls": 4}
    elif damage == "prompt_version":
        raw["prompt_version"] = "v3"
    elif damage == "meta_version":
        raw["metadata"] = {"prompt_version": "v1"}
    elif damage == "grade":
        raw[next(iter(alert_latency.grading_feedback.FIELDS))] = True
    elif damage == "wrong_archive":
        raw["tool_calls"][0]["result"]["data"] += " "
    elif damage == "unverified":
        raw["unverified_chat_history"] = True
    elif damage == "shifted":
        trace["events"][0]["visible_from"] += 1
    elif damage == "bad_log":
        msg[2]["content"] += "?"
    elif damage == "clean_claim":
        raw["answer"]["root_causes"][1]["explains"] = "解释一个 HTTP 500，贡献未知"
        msg[-1]["content"] = raw["analysis"] = json.dumps(raw["answer"], ensure_ascii=False)
    elif damage == "rejected":
        trace["state"] = "abstain"
    elif damage == "second_source":
        raw["messages"] = deepcopy(msg)
    else:
        raise AssertionError(damage)
    # Exercise the individual veto even if someone rebuilt the local index.
    view["record_digest"] = alert_latency.reviewer.digest(raw)
    assert alert_latency.inspect(raw, trace, sample, view, ar.build_prompt) is None


@pytest.mark.parametrize(
    ("preface", "statement"),
    [
        ("下面的结论作废。", None),
        ("剔除这笔拒卡，P50 仍是 502 毫秒。", None),
        (
            "",
            "解释用户侧 999 个请求中有 1 个 HTTP 500（0.1%）和 99 笔下单中有 1 笔失败（1%）；对延迟贡献为0%",
        ),
        ("", "说明 1 个 HTTP 500，属于昨天另一笔拒卡；对延迟贡献为0%"),
        ("排查完成。", None),
    ],
)
def test_qualifications_and_the_entire_claim_must_be_checked(tmp_path, preface, statement):
    _, raw, sample, _ = run_receiver(tmp_path)
    msg = raw["conversation_history"]
    if statement:
        raw["answer"]["root_causes"][1]["explains"] = statement
    raw["analysis"] = msg[-1]["content"] = (
        preface + "\n```json\n" + json.dumps(raw["answer"], ensure_ascii=False) + "\n```"
    )
    assert ar.parse_answer(raw["analysis"], strict=True) == raw["answer"]
    view = sample_match.diagnose(raw, sample)
    result = alert_latency.inspect(raw, trajectory.review(raw), sample, view, ar.build_prompt)
    assert bool(result) == (preface == "排查完成。")


def test_same_aggregates_different_membership_cannot_override_the_published_view(tmp_path):
    _, raw, sample, _ = run_receiver(tmp_path / "first")
    _, other, another, _ = run_receiver(tmp_path / "second", "absent")
    assert raw == other
    view = sample_match.diagnose(raw, sample)
    assert view["matched"] == 2 and sample_match.diagnose(raw, another)["matched"] == 1
    assert alert_latency.inspect(raw, trajectory.review(raw), another, view, ar.build_prompt) is None


@pytest.mark.parametrize("clock", ["00:00:00", "15:32:00", "00:00:01"])
def test_a_clock_on_a_cart_claim_must_fit_all_completion_lines(tmp_path, clock):
    _, raw, sample, _ = run_receiver(tmp_path, "cart")
    raw["answer"]["root_causes"][1]["explains"] = (
        f"解释 {clock} 那 4 个 /cart 500（监控窗口之外）；对下单延迟贡献 0"
    )
    raw["analysis"] = raw["conversation_history"][-1]["content"] = json.dumps(
        raw["answer"], ensure_ascii=False
    )
    view = sample_match.diagnose(raw, sample)
    note = alert_latency.inspect(raw, trajectory.review(raw), sample, view, ar.build_prompt)
    assert bool(note) == (clock == "00:00:00")
    assert clock not in alert_latency.markdown(note)
