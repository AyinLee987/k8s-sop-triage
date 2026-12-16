"""Issue-time estimates and retrospective classifications require different evidence."""

import json
from copy import deepcopy

import pytest
from test_log_stages import POD, TERM, page, record
from test_trajectory_cost import SECRET, fixture

from scripts import log_retry_review as review
from triage import log_retry

WINDOW = {"start_time": "2025-12-31T23:59:58Z", "end_time": "2025-12-31T23:59:59Z"}


def sample(*pages):
    raw = fixture(*([] for _ in pages))
    linked = record(*pages)
    raw.update(messages=linked["messages"], tool_calls=linked["tool_calls"])
    for m in raw["messages"]:
        m["token_count"] = 7
    raw["metadata"]["tokens"]["tools_tokens"] = len(pages) * 7
    return raw


def change(raw, status="error"):
    msg = raw["messages"][3]
    msg["content"] = msg["content"].split("\n" + ("=" * 80))[0] + log_retry.REPEAT_TEXT + ":\n\n"
    saved = raw["tool_calls"][1]["result"]
    saved.update(status=status, data=None, error=log_retry.REPEAT_TEXT if status == "error" else None)


def test_audit_is_local_to_decisions_even_if_results_and_final_change():
    raw = sample(page(**WINDOW), page(**WINDOW))
    raw["tool_calls"].reverse()
    initial = deepcopy(raw)
    first = review.audit(raw)
    assert raw == initial
    assert first["counts"] == {
        "flagged_exposure": 7,
        "flagged_tokens_once": 7,
        "log_requests": 2,
        "prefixes": 2,
        "reason_unchanged": 1,
        "state_compare": 1,
        "state_first": 1,
        "verified_empty": 2,
        "zero": 1,
        "zero_no_data": 1,
    }
    (entry,) = first["comparisons"]
    step = entry["request"]
    assert step["call"] == 1 and step["prior"] == [2]
    assert step["turn"] == 2 and step["visible_from"] == 2 and entry["reply"]["visible_from"] == 3
    assert "status" not in step and step["bounds"] == [0, 0] and step["changes"] == []
    raw["messages"][-1]["content"] = SECRET
    raw["messages"][3]["content"] = SECRET
    raw["tool_calls"][0]["result"].update(data=SECRET, status="success")
    other = review.audit(raw)
    assert other["comparisons"][0]["request"] == step
    assert other["counts"]["zero_success"] == 1
    assert other["comparisons"][0]["reply"]["kind"] == "unchecked"
    assert all(k not in json.dumps([first, other]) for k in (SECRET, TERM, POD, WINDOW["end_time"]))


def test_refusal_text_alone_does_not_identify_status():
    raw = sample(page(**WINDOW), page(**WINDOW))
    change(raw)
    (blocked,) = review.audit(raw)["comparisons"]
    assert blocked["recorded"]["repeat_refusal"] is True
    assert blocked["reply"]["kind"] == "repeat_text"
    saved = raw["tool_calls"][1]["result"]
    for change_one in (
        {"status": "success", "error": None},
        {"error": log_retry.REPEAT_TEXT + " "},
        {"params": {}},
        {"params": None},
    ):
        alternate = deepcopy(raw)
        alternate["tool_calls"][1]["result"].update(**change_one)
        (row,) = review.audit(alternate)["comparisons"]
        assert row["request"] == blocked["request"] and row["reply"] == blocked["reply"]
        assert not row["recorded"].get("repeat_refusal")
    raw["messages"][3]["content"] += "-"
    assert saved["error"] == log_retry.REPEAT_TEXT
    assert not review.audit(raw)["counts"].get("repeat_refusal")


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("level", ["message", "call"])
def test_message_and_archive_must_agree_on_empty_status_without_rewriting_prefix(index, level):
    raw = sample(page(**WINDOW), page(**WINDOW))
    raw["tool_calls"].reverse()
    expected = review.audit(raw)
    source = raw["messages"][2 * index + 1] if level == "message" else raw["tool_calls"][1 - index]
    source.update(status="no_data", error=False, return_code=0)
    assert review.audit(raw) == expected
    source["status"] = "success"
    report = review.audit(raw)
    assert report["counts"]["verified_empty"] == report["counts"]["unverified_empty"] == 1
    (comparison,) = report["comparisons"]
    for key in ("request", "previous", "reply"):
        assert comparison[key] == expected["comparisons"][0][key]
    field = "previous_empty_unverified" if index == 0 else "empty_unverified"
    assert comparison["recorded"][field] is True


@pytest.mark.parametrize("source", ["message", "call", "result"])
@pytest.mark.parametrize("field,value", [("error", SECRET), ("return_code", 1), ("return_code", False)])
def test_unverified_prior_page_cannot_corroborate_a_refusal(source, field, value):
    raw = sample(page(**WINDOW), page(**WINDOW))
    change(raw)
    call = raw["tool_calls"][0]
    entry = {"message": raw["messages"][1], "call": call, "result": call["result"]}[source]
    entry[field] = value
    report = review.audit(raw)
    assert not report["counts"].get("verified_empty")
    assert not report["counts"].get("repeat_refusal")
    if source == "message":
        assert not report["comparisons"]  # The failure was visible before dispatch.
    else:
        assert report["comparisons"][0]["recorded"]["previous_empty_unverified"]
    assert SECRET not in json.dumps(report)


def test_error_explicitly_confirmed_by_the_tool_message_can_be_verified_after_dispatch():
    raw = sample(page(**WINDOW), page(**WINDOW))
    change(raw)
    raw["tool_calls"].reverse()
    expected = review.audit(raw)["comparisons"][0]["request"]
    raw["tool_calls"][0].update(status="error", error=log_retry.REPEAT_TEXT, return_code=None)
    raw["tool_calls"][0]["result"].update(data="", return_code=0)
    raw["messages"][3].update(status="error", error=log_retry.REPEAT_TEXT)
    original = deepcopy(raw)
    report = review.audit(raw)
    assert raw == original
    (comparison,) = report["comparisons"]
    assert comparison["request"] == expected
    assert comparison["reply"]["kind"] == "unchecked"
    assert comparison["recorded"]["repeat_refusal"] and report["counts"]["repeat_refusal"] == 1
    assert log_retry.REPEAT_TEXT.splitlines()[0] not in json.dumps(report)


@pytest.mark.parametrize("level", ["call", "message"])
@pytest.mark.parametrize(
    "fields",
    [
        {"status": "success"},
        {"status": "no_data"},
        {"status": None},
        {"error": SECRET},
        {"error": 0},
        {"return_code": 1},
        {"return_code": False},
    ],
)
def test_conflicting_refusal_fields_cannot_prove_a_guard_decision(level, fields):
    raw = sample(page(**WINDOW), page(**WINDOW))
    change(raw)
    expected = review.audit(raw)["comparisons"][0]["request"]
    target = raw["messages"][3] if level == "message" else raw["tool_calls"][1]
    target.update(fields)
    report = review.audit(raw)
    assert report["comparisons"][0]["request"] == expected
    assert not report["comparisons"][0]["recorded"].get("repeat_refusal")
    assert not report["counts"].get("repeat_refusal")
    assert SECRET not in json.dumps(report)


@pytest.mark.parametrize("defect", ["echo", "id", "bare", "data", "code"])
def test_exact_error_still_requires_matching_header_parameters_and_result(defect):
    raw = sample(page(**WINDOW), page(**WINDOW))
    change(raw)
    message = raw["messages"][3]
    message["status"] = "error"
    saved = raw["tool_calls"][1]["result"]
    if defect == "echo":
        message["content"] = message["content"].replace(POD, SECRET)
    elif defect == "id":
        message["content"] = message["content"].replace('"tool_call_id": "1"', '"tool_call_id": "0"')
    elif defect == "bare":
        message["content"] = log_retry.REPEAT_TEXT + ":\n\n"
    elif defect == "data":
        saved["data"] = SECRET
    else:
        saved["return_code"] = 1
    assert not review.audit(raw)["counts"].get("repeat_refusal")


@pytest.mark.parametrize(
    "kind", ["same_include", "same_exclude", "time_subset", "contradiction", "source", "other_zero"]
)
def test_zero_has_a_local_reason_and_does_not_predict_live_results(kind):
    cases = {
        "same_include": (page(5, 0, 0), page(9, 0, 0, start_time="-120", limit=2)),
        "same_exclude": (page(5, 2, 2), page(8, 3, 3, start_time="-120")),
        "time_subset": (page(**WINDOW), page(**WINDOW, exclude_filter=None)),
        "contradiction": (page(3, 0), page(4, 3, 3, exclude_filter=TERM)),
        "source": (page(0, 0), page(3, 2, 0, limit=11)),
        "other_zero": (page(3, 0, filter="err"), page(3, 0, filter="error")),
    }
    before, after = cases[kind]
    (entry,) = review.audit(sample(before, after))["comparisons"]
    step = entry["request"]
    assert step["reason"] == kind and step["bounds"] == [0, 0]
    assert step["changes"] and "status" not in step


def test_parallel_previous_batch_is_counted_separately():
    raw = sample(page(), page(), page())
    messages = raw["messages"]
    messages[0]["tool_calls"].extend(messages.pop(2)["tool_calls"])
    raw["num_llm_calls"] -= 1
    counts = review.audit(raw)["counts"]
    assert counts["prefixes"] == 2 and counts["log_requests"] == 3
    assert counts["state_parallel"] == 1 and "zero" not in counts


def test_unknown_timing_and_moving_window_need_uncertainty():
    raw = sample(page(), page())
    report = review.audit(raw)
    (row,) = report["comparisons"]
    assert row["request"]["bounds"] == [0, 43] and row["request"]["clock"] == "moving"
    assert report["counts"]["possible_no_data"] == 1
    future = sample(page(start_time=WINDOW["start_time"], end_time="2026-01-01T00:00:10Z"), page())
    assert not review.audit(future)["comparisons"]


@pytest.mark.parametrize(
    "fault",
    ["saved_error", "wrong_params", "wrong_params_and_status", "missing_reply", "compaction", "future"],
)
def test_inconsistent_ledger_or_prefix_aborts(fault, monkeypatch):
    raw = sample(page(), page())
    if fault == "saved_error":
        raw["tool_calls"][0]["result"]["status"] = "error"
    elif fault in ("wrong_params", "wrong_params_and_status"):
        raw["tool_calls"][0]["result"]["params"]["limit"] = 99
        if fault == "wrong_params_and_status":
            raw["messages"][1]["status"] = "success"
    elif fault == "missing_reply":
        raw["messages"].pop(3)
    elif fault == "compaction":
        raw["num_compactions"] = 1
    else:
        scan = log_retry.scan

        def leak(messages, indices):
            data = scan(messages, indices)
            data["decisions"][0]["leak"] = len(messages)
            return data

        monkeypatch.setattr(log_retry, "scan", leak)
    with pytest.raises(ValueError):
        review.audit(raw)


def test_cli_writes_new_summary_only(tmp_path, monkeypatch, capsys):
    raw = sample(page(), page())
    monkeypatch.setattr(review.trajectory_cost, "sources", lambda src: [tmp_path / "FL02-r1.json"])
    monkeypatch.setattr(review.holmes_io, "read_response", lambda p: raw)
    path = tmp_path / "result.json"
    assert review.main(["--out", str(path)]) == 0
    text = path.read_text(encoding="utf8")
    out = json.loads(text)
    assert list(out["runs"]) == ["FL02-r1"]
    assert json.loads(capsys.readouterr().out) == out["counts"]
    assert out["counts"]["with_comparison"] == 1
    assert out["counts"]["with_zero"] == 0
    assert all(s not in text for s in (POD, TERM, SECRET, "tool_call_id"))
    with pytest.raises(SystemExit):
        review.main(["--out", str(path)])
    assert path.read_text(encoding="utf8") == text
