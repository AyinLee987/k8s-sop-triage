"""An instrumented synthetic diagnosis remains an ordinary V4 JSON report."""

import copy
import json

import pytest
from test_visible_failures import CODE, POD, logs, pair, record

from scripts.trajectory_review import prepare
from triage import diagnosis_draft, log_coverage, timeline_notes, wording
from triage import log_assertions as assertions
from triage.reviewer import packet, propose, validate
from triage.trajectory import parse_report, review

TOKEN = "[[log:none:http_500:all_visible]]"
PRIVATE = "private-reason"


def sample(*pages, text=PRIVATE + " " + TOKEN, obj="frontend"):
    raw = record(*([page] for page in pages), why=text, obj=obj)
    report = parse_report(raw)
    report["explanation"] = "synthetic"
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    raw.update(prompt_version="v4", log_assertion_mode=assertions.MODE)
    return raw


def inspect(raw):
    old = copy.deepcopy(raw)
    tr = review(raw)
    view = assertions.inspect(raw, tr)
    assert raw == old
    assert not wording.plan(raw, tr, None, log_coverage.inspect(raw, tr), None)
    return tr, view


def verify(raw):
    tr, view = inspect(raw)
    (row,) = view["items"]
    findings = [f for f in tr["findings"] if f["code"] == "visible_log_conflict"]
    if row["state"] == "refuted":
        (finding,) = findings
        assert finding["calls"] == [row["call"]] and finding["action"] == "check"
    else:
        assert not findings
    return row


def test_first_counterexample_reaches_timeline_and_private_note_not_edit_or_accepted_grade(tmp_path):
    e, d = pair()
    raw = sample(logs(e, d, omitted=20), logs(e, d))
    assert diagnosis_draft._v4(parse_report(raw))
    trace, view = inspect(raw)
    item = verify(raw)
    assert item["call"] == 1 and item["visible_from"] == 2 and item["count"] == 1 and trace["turns"] == 3
    assert item["checked_pages"] == 2
    assert "从第 2 轮起" in assertions.markdown(view)
    task = packet(trace, "anonymous")
    assert propose(task)["edits"] == []
    with pytest.raises(ValueError):
        validate(
            task, {"digest": task["digest"], "edits": [{"finding": 0, "decision": "reopen", "calls": [1]}]}
        )
    rows = copy.deepcopy(trace["findings"])
    timeline_notes.extend(raw, trace, rows)
    (conflict,) = [r for r in rows if r["code"] == "visible_log_conflict"]
    assert conflict["claim"] == "not_causes.0.why" and conflict["focus_turn"] == 3
    assert "draft_field" not in conflict and conflict["cards"][0]["call"] == 1
    src = tmp_path / "FL91-r1.json"
    src.write_text(json.dumps(raw), encoding="utf-8")
    out = tmp_path / "run"
    summary = prepare(src, out)
    assert summary["assertions_notes"] == 1 and summary["wording_notes"] == summary["baseline_edits"] == 0
    text = (out / "local/assertions.md").read_text(encoding="utf-8")
    assert "未见 HTTP 500" in text and "调用 #1" in text
    for value in (POD, TOKEN, PRIVATE, "private detail", "synthetic-id"):
        assert value not in json.dumps([task, rows, view], ensure_ascii=False) + text


@pytest.mark.parametrize(
    "status,paired,expected",
    [
        (200, False, []),
        (400, False, []),
        (500, False, ["http_500", "http_5xx"]),
        (503, True, ["http_5xx", "paired_errors"]),
        (502, False, ["http_5xx"]),
        (500, True, ["http_500", "http_5xx", "paired_errors"]),
    ],
)
def test_marker_selects_only_the_claimed_measure(status, paired, expected):
    e, d = pair(**{CODE: status})
    for measure in ("http_500", "http_5xx", "paired_errors"):
        text = "请复核该排除依据。 " + TOKEN.replace("http_500", measure)
        row = verify(sample(logs(*([e, d] if paired else [d])), text=text))
        assert row["state"] == ("refuted" if measure in expected else "no_counterexample")
        assert row["measure"] == measure


@pytest.mark.parametrize(
    "text",
    [
        TOKEN,
        " " + TOKEN,
        "日志无错误" + TOKEN,
        "日志无错误 " + TOKEN + "。",
        "日志无错误 " + TOKEN + " 该说法不成立",
        "日志无错误 " + TOKEN + " " + TOKEN,
        "日志无错误 " + TOKEN.replace("all_visible", "unknown"),
        "日志无错误 " + TOKEN.replace("http_500", "http_501"),
        "日志无错误 " + TOKEN[:-1],
        "日志无错误 [[bad]] " + TOKEN,
    ],
)
def test_partial_or_ambiguous_marker_is_not_eligible_for_any_rewrite(text):
    row = verify(sample(logs(*pair(), omitted=3), text=text))
    assert row["state"] == "unverifiable" and row["reason"] == "bad_form"


def test_no_marked_reply_does_not_count_as_no_counterexample():
    raw = sample(logs(*pair()), text="只核对了资源指标")
    assert verify(raw)["state"] == "missing"
    raw = sample(logs(*pair()), obj="paymentservice")
    assert verify(raw)["reason"] == "bad_target"
    raw = sample(logs(*pair()), obj="frontend-elsewhere")
    assert verify(raw)["reason"] == "no_pages"


def test_legacy_input_or_wrong_version_cannot_activate_the_experiment():
    raw = sample(logs(*pair()))
    raw.pop("log_assertion_mode")
    assert inspect(raw)[1] is None
    raw["log_assertion_mode"] = "mismatched"
    assert inspect(raw)[1]["reason"] == "wrong_mode"
    raw.update(prompt_version="v3", log_assertion_mode=assertions.MODE)
    assert inspect(raw)[1]["reason"] == "wrong_mode"


def test_incomplete_run_is_not_a_valid_signal():
    raw = sample(logs(*pair()))
    raw["finish_reason"] = "length"
    tr, view = inspect(raw)
    assert tr["state"] == "abstain" and view["reason"] == "invalid_report"
    assert not view["items"]


def test_bad_page_prevents_a_clean_bill_of_health_but_not_a_counterexample_on_another_page():
    not_readable = logs("ordinary startup message")
    assert verify(sample(not_readable))["reason"] == "no_pages"
    clean = logs(pair("other", **{CODE: 200})[1])
    assert verify(sample(not_readable, clean))["reason"] == "missing_pages"
    row = verify(sample(not_readable, logs(*pair())))
    assert row["state"] == "refuted" and row["call"] == 2 and row["checked_pages"] == 1
    assert row["requested_pages"] == 2


def test_same_request_must_be_present_together_and_in_the_declared_pod():
    e, d = pair()
    text = "请复核。 " + TOKEN.replace("http_500", "paired_errors")
    assert verify(sample(logs(e), logs(d), text=text))["state"] == "unverifiable"
    raw = sample(
        logs(*pair("other"), pod_name="frontend-old"), logs(e, d), obj="boutique/pod/" + POD, text=text
    )
    assert verify(raw)["call"] == 2
    raw = sample(logs(e, d), logs({**d, CODE: 200}), text=text)
    assert verify(raw)["state"] == "unverifiable"
