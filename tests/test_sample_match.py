"""Match simulated monitor traffic to the exact responses the investigator could read."""

import json
from types import SimpleNamespace

import pytest
from test_alert_receiver import Clock, alert, ar
from test_failure_timing import ELAPSED, ok
from test_frontend_failures import SECRET, done, text, trace

from scripts.trajectory_review import prepare
from triage import remediate, sample_match
from triage.kube import KubeResult
from triage.reviewer import digest, packet
from triage.symptom_scope import MARKER
from triage.trajectory import review


def observe(*polls, sample=True):
    calls = []

    def fake(args, timeout):
        calls.append(args)
        rows = polls[len(calls) - 1]
        return KubeResult(rows is not None, text(rows or []))

    seconds = (len(polls) - 1) * 15
    func = sample_match.observe if sample else remediate.observe
    result = func(
        SimpleNamespace(_run=fake),
        "2026-01-02T00:00:00Z",
        min_seconds=seconds,
        max_seconds=seconds,
        sleep=lambda _: None,
    )
    assert len(calls) == len(polls)
    return result


def data(stats, *pages, **options):
    record = trace(*pages, **options)
    prompt = MARKER + remediate.describe(stats, checkout=True)
    record["before"] = stats
    record["messages"].insert(0, {"role": "user", "content": prompt})
    return record


def test_only_final_successful_poll_contributes_and_tool_metadata_is_not_evidence():
    first = [ok(1)]
    last = [ok(1), ok(1), ok(2, ms=10), done(3, **{ELAPSED: 230})]
    stats, sample = observe(first, last)
    assert stats == observe(first, last, sample=False)
    assert stats["duplicate_requests"] == 1
    record = data(stats, [ok(0), *first, ok(1)], [ok(1), last[-1]])
    record["tool_calls"][0]["result"]["data"] = text(last)
    record["tool_calls"].reverse()
    view = sample_match.inspect(record, sample)
    assert view["record_digest"] == digest(record)
    assert view["requests"] == 3 and view["unconfirmed"] == 1
    assert view["matched"] == 2 and view["absent"] == 1
    assert view["changed"] == view["unknown"] == 0
    assert view["coverage"] == {
        "orders": {"matched": 1, "total": 2},
        "slow": {"matched": 2, "total": 2},
        "http_5xx": {"matched": 1, "total": 1},
    }
    assert [(p["call"], p["visible_from"], p["matched"]) for p in view["pages"]] == [(2, 2, 1), (1, 3, 1)]
    rendered = sample_match.markdown(view)
    assert "| #2 | 2 | 1 | 1 |" in rendered and "未匹配无法证明" in rendered
    with pytest.raises(TypeError):
        json.dumps(sample)
    for marker in (SECRET, "frontend-abc", "2026-", "/cart", "http.req", "token"):
        assert marker not in json.dumps(view) + rendered + repr(sample)


@pytest.mark.parametrize(
    "fields",
    [
        {"session": "changed"},
        {"http.req.path": "/different"},
        {"http.req.method": "GET"},
        {"http.resp.status": 400},
        {ELAPSED: 181},
        {"timestamp": "2026-01-01T00:00:00.000000001Z"},
    ],
)
def test_same_request_id_with_other_facts_is_not_a_match(fields):
    stats, sample = observe([ok(1)])
    other = ok(1, **fields)
    view = sample_match.inspect(data(stats, [other]), sample)
    assert view["changed"] == view["unconfirmed"] == 1 and view["matched"] == 0
    for pages in (([other], [ok(1)]), ([ok(1)], [other])):
        view = sample_match.inspect(data(stats, *pages), sample)
        assert view["unknown"] == 1 and not view["matched"] and not view["changed"]


def test_time_zone_duration_representation_and_repeated_pages_do_not_break_identity():
    stats, sample = observe([ok(1)])
    other = ok(1, timestamp="2026-01-01T08:00:00+08:00", ms="180.0")
    view = sample_match.inspect(data(stats, [ok(1)], [other]), sample)
    assert view["matched"] == 1 and not view["unconfirmed"]
    assert not view["pages"][-1]["matched"]


def test_equal_aggregates_do_not_prove_the_two_underlying_samples_agree():
    stats, sample_a = observe([ok(1), ok(2)])
    same, sample_b = observe([ok(3), ok(4)])
    assert same == stats
    record = data(stats, [ok(1), ok(2)])
    assert sample_match.inspect(record, sample_a)["matched"] == 2
    assert sample_match.inspect(record, sample_b)["absent"] == 2


def test_incomplete_monitor_id_does_not_establish_absence():
    partial = ok(11)
    partial.pop("http.req.id")
    stats, sample = observe([ok(1), partial])
    view = sample_match.inspect(data(stats, [ok(1), ok(2)]), sample)
    assert view["unknown"] == 1 and not view["absent"] and view["matched"] == 1


def test_conflicting_completion_time_invalidates_current_and_withdraws_historical_matches():
    log = text([ok(1), ok(1, end=1)])
    stats, sample = observe([ok(1), ok(1, end=1)])
    assert stats["requests"] == 1 and stats["invalid_requests"] == 1 and sample is None
    assert stats["observation_error"] == "invalid_request_complete"
    old = {k: v for k, v in stats.items() if k not in (
        "observation_revision", "observation_error", "summary_revision", "seconds_basis"
    )}
    old.update(invalid_requests=0, duplicate_requests=1)
    historical = sample_match.Sample(old, remediate._window(log)[0], log)
    view = sample_match.inspect(data(old, [ok(1)]), historical)
    assert view["unknown"] == 1 and not view["matched"]


def test_timestamp_identity_spans_polls_and_is_independent_of_offset():
    stats, sample = observe([ok(1)], [ok(1, end=1)])
    assert stats["observation_error"] == "inconsistent_frontend_window" and sample is None
    same = ok(1, timestamp="2026-01-01T08:00:00+08:00")
    stats, sample = observe([ok(1)], [same, ok(1)])
    assert stats["duplicate_requests"] == 1 and sample is not None


@pytest.mark.parametrize("last", [None, [], [ok(1, ms=-1)], [ok(2), ok(2, ms=400)]])
def test_no_capture_from_a_prior_partial_empty_or_corrupt_poll(last):
    first = [ok(1)]
    stats, sample = observe(first, last)
    assert sample is None and stats == observe(first, last, sample=False)


def test_sample_check_failure_does_not_retry_live_observation(monkeypatch):
    def fail(*_):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(sample_match, "Sample", fail)
    stats, sample = observe([ok(1)])
    assert stats["requests"] == 1 and sample is None


@pytest.mark.parametrize(
    "problem", ["before", "user", "duplicate", "unlinked", "wrong_tool", "run_error", "missing"]
)
def test_only_the_rendered_sample_and_complete_investigation_are_eligible(problem, tmp_path):
    stats, sample = observe([ok(1)])
    record = data(stats, [ok(1)], previous=problem == "wrong_tool")
    if problem == "before":
        stats["seconds"] += 15
    elif problem == "user":
        record["messages"][0]["content"] += "?"
    elif problem == "duplicate":
        record["messages"].insert(0, record["messages"][0])
    elif problem == "unlinked":
        record["messages"][2]["tool_call_id"] = "other"
    elif problem == "run_error":
        record["error"] = "timeout"
    elif problem == "missing":
        sample = None
    assert sample_match.inspect(record, sample) is None
    if problem == "wrong_tool":
        # No usable log page, but the final monitor poll still supplies the private matrix.
        sample_match.publish(tmp_path, record, sample)
        restored = sample_match.restore(tmp_path, record)
        assert restored["reason"] == "frontend" and restored["matrix"]["checkout"] == [0, 1, 0]
        assert "matched" not in restored
        return
    with pytest.raises(ValueError, match="unavailable"):
        sample_match.publish(tmp_path, record, sample)
    assert not list(tmp_path.iterdir())


def test_companion_report_is_keyed_to_the_original_result_and_cannot_overwrite_it(tmp_path):
    stats, sample = observe([ok(1)])
    record = data(stats, [ok(1)])
    key = digest(record)
    folder = sample_match.publish(tmp_path, record, sample)
    assert folder == tmp_path / key and digest(record) == key
    view = json.loads((folder / "sample.json").read_bytes())
    assert view == sample_match.inspect(record, sample)
    assert (folder / "sample.md").read_text(encoding="utf8") == sample_match.markdown(view)
    with pytest.raises(FileExistsError):
        sample_match.publish(tmp_path, record, sample)
    assert list(tmp_path.iterdir()) == [folder]
    with pytest.raises(ValueError, match="one investigation"):
        src = tmp_path / "inputs"
        src.mkdir()
        (src / "incident.json").write_text(json.dumps(record), encoding="utf8")
        prepare(src, tmp_path / "review", sample=sample)


def test_alert_to_atomic_local_report_keeps_original_investigation_and_packet_intact(tmp_path):
    clock = Clock()
    stats, sample = observe([ok(1), ok(2)])
    prompts = []

    def chat(prompt, system):
        prompts.append(prompt)
        record = trace([ok(1), ok(3)])
        answer = json.dumps({"root_causes": []})
        record["messages"][-1]["content"] = answer
        return {
            "conversation_history": [{"role": "user", "content": prompt}, *record["messages"]],
            "analysis": answer,
            "tool_calls": record["tool_calls"],
        }

    receiver = ar.Receiver(
        "local",
        tmp_path,
        ar.Gate(90, 3, clock),
        lambda _: (stats, sample),
        chat,
        "system",
        clock,
        offline_review=True,
    )
    _, incident = receiver.handle({"alerts": [alert()]}, inline=True)
    folder = tmp_path / incident
    record = json.loads((folder / "incident.json").read_bytes())
    assert prompts == [record["prompt"]] and SECRET not in prompts[0]
    assert record["observed"] == stats and "sample" not in record
    assert SECRET not in (tmp_path / "events.jsonl").read_text(encoding="utf8")
    local = folder / "review/local"
    (ticket,) = json.loads((local / "index.json").read_bytes())
    view = json.loads((local / ticket / "sample.json").read_bytes())
    assert view["matched"] == view["unconfirmed"] == view["absent"] == 1
    assert view["record_digest"] == digest(record)
    assert SECRET not in (local / "sample.md").read_text(encoding="utf8")
    assert json.loads((folder / "review/packets" / (ticket + ".json")).read_bytes()) == packet(
        review(record), ticket
    )


def test_single_visible_text_block_permits_a_sample_but_never_trust_local_prompt_alone():
    stats, sample = observe([ok(1)])
    raw = data(stats, [ok(1)])
    user = raw["messages"][0]
    raw["prompt"] = user["content"]
    block = {"type": "text", "text": raw["prompt"]}
    user["content"] = [block]
    assert sample_match.inspect(raw, sample)["matched"] == 1
    for bad in ([block, block], [{"type": "tool", "text": raw["prompt"]}], "", []):
        user["content"] = bad
        assert sample_match.diagnose(raw, sample)["reason"] == "measurement"
    raw["messages"].pop(0)
    assert sample_match.diagnose(raw, sample)["reason"] == "measurement"


def test_unreadable_payload_does_not_imply_zero_matches():
    stats, sample = observe([ok(1)])
    raw = data(stats, ["cannot parse"])
    view = sample_match.diagnose(raw, sample)
    assert view["reason"] == "completions" and "matched" not in view
    assert "不能据此判定" in sample_match.markdown(view)
    assert sample_match.diagnose(data(stats, [ok(1)], container="other"), sample)["reason"] == "frontend"
    assert sample_match.diagnose(dict(raw, error="failed"), sample)["reason"] == "trace"


def test_saved_summary_replay_rechecks_the_answer_without_reading_saved_prose(tmp_path):
    stats, sample = observe([ok(1), ok(2)])
    raw = data(stats, [ok(1), ok(3)])
    source, saved = tmp_path / "trace.json", tmp_path / "saved"
    source.write_text(json.dumps(raw), encoding="utf8")
    folder = sample_match.publish(saved, raw, sample)
    (folder / "sample.md").write_text(SECRET, encoding="utf8")
    out = tmp_path / "replayed"
    assert prepare(source, out, sample_dir=saved)["sample_notes"] == 1
    local = out / "local"
    note = (local / "sample.md").read_text(encoding="utf8")
    assert SECRET not in note and "本次只核对" in note
    (ticket,) = json.loads((local / "index.json").read_bytes())
    view = json.loads((local / ticket / "sample.json").read_bytes())
    assert view == {**sample_match.inspect(raw, sample), "saved": True}
    assert json.loads((out / "packets" / (ticket + ".json")).read_bytes()) == packet(review(raw), ticket)
    assert sample_match.restore(saved, dict(raw, extra=1))["reason"] == "missing"


@pytest.mark.parametrize(
    "bad",
    [
        {"matched": True},
        {"matched": -1},
        {"unconfirmed": 0},
        {"record_digest": SECRET},
        {"version": 999},
        {"raw": SECRET},
        {"pages": [{"call": 1}]},
        {"pages": False},
        {"coverage": None},
        {"page_field": {"visible_from": 1}},
        {"page_field": {"matched": True}},
        {"page_field": {"absent": 50}},
        {"page_field": {"call": 2}},
        {"page_field": {"unknown": -1}},
        {"route": "wrong"},
    ],
)
def test_edited_local_summary_cannot_inject_fields_or_claim_unseen_orders(tmp_path, bad):
    stats, sample = observe([ok(1), done(2, **{ELAPSED: 9})])
    raw = data(stats, [ok(1), ok(3)])
    folder = sample_match.publish(tmp_path, raw, sample)
    path = folder / "sample.json"
    value = json.loads(path.read_bytes())
    if "page_field" in bad:
        value["pages"][0].update(bad["page_field"])
    elif "route" in bad:
        value["coverage"]["orders"]["matched"] = 0
    else:
        value.update(bad)
    path.write_text(json.dumps(value), encoding="utf8")
    view = sample_match.restore(tmp_path, raw)
    assert view["reason"] == "invalid" and SECRET not in sample_match.markdown(view)


def twin(slow_order, *, with_logs=True):
    a, b = (200, 100) if slow_order else (100, 200)
    rows = [ok(1, ms=a), ok(2, ms=250), ok(3, ms=300)]
    rows.extend(done(i, **{ELAPSED: ms, "http.resp.status": 200}) for i, ms in enumerate((50, 70, b), 4))
    stats, sample = observe(rows)
    raw = data(stats, [rows[1], rows[3]] if with_logs else ["unreadable"])
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(
        {"root_causes": [{"object": "frontend", "cause": SECRET, "explains": "3/6 个超 180ms 请求全部是下单"}]}
    )
    return raw, sample


@pytest.mark.parametrize("with_logs", [True, False])
def test_offline_claim_check_can_use_full_monitor_counts_even_without_any_visible_page(tmp_path, with_logs):
    original, same = twin(True, with_logs=with_logs)
    counterexample, other = twin(False, with_logs=with_logs)
    assert original == counterexample
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(original), encoding="utf8")
    for i, sample in enumerate((same, other)):
        root = tmp_path / str(i)
        saved = sample_match.publish(root, original, sample)
        restored = sample_match.restore(root, original)
        assert restored["matrix"]["checkout"] == ([0, 0, 3] if i == 0 else [1, 0, 2])
        assert ("matched" in restored) == with_logs
        assert SECRET not in (saved / "sample.json").read_text(encoding="utf8")
        for kind, params in (("live", {"sample": sample}), ("saved", {"sample_dir": root})):
            folder = root / kind
            result = prepare(src, folder, **params)
            assert result["cross_notes"] == i and result["baseline_edits"] == 0
            (ticket,) = json.loads((folder / "local/index.json").read_bytes())
            assert json.loads((folder / "packets" / (ticket + ".json")).read_bytes()) == packet(
                review(original), ticket
            )
            if i:
                lines = (folder / "local/cross.md").read_text(encoding="utf8")
                assert "1 笔来自下单以外" in lines and SECRET not in lines
    assert prepare(src, tmp_path / "no-sample")["cross_notes"] == 0


def test_identical_answer_with_different_hidden_sample_cannot_reuse_first_run(tmp_path):
    original, a = twin(True)
    same, b = twin(False)
    assert original == same
    dest = sample_match.publish(tmp_path, original, a)
    first = (dest / "sample.json").read_bytes()
    with pytest.raises(FileExistsError):
        sample_match.publish(tmp_path, same, b)
    assert first == (dest / "sample.json").read_bytes()
    assert sample_match.restore(tmp_path, same)["reason"] == "ambiguous"


def test_v1_without_an_identity_matrix_stays_readable_and_does_not_suggest_a_claim_change(tmp_path):
    raw, sample = twin(False)
    source = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    view = json.loads(source.read_bytes())
    assert view.pop("matched_matrix") == {"checkout": [0, 0, 1], "other": [1, 0, 0]}
    view.pop("matrix")
    view.pop("proof")
    view["version"] = 1
    source.write_text(json.dumps(view), encoding="utf8")
    assert sample_match.restore(tmp_path, raw) == {**view, "saved": True}


@pytest.mark.parametrize(
    "matrix",
    [
        {"checkout": [True, 0, 2], "other": [2, 0, 1]},
        {"checkout": [0, 0, 3], "other": [0, 0, 3]},
        {"checkout": [1, 0, 2], "other": [3, 0, 0]},
    ],
)
def test_edited_matrix_fails_conservation(tmp_path, matrix):
    raw, sample = twin(False)
    source = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    view = json.loads(source.read_bytes())
    view["matrix"] = matrix
    source.write_text(json.dumps(view), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"


def test_overlay_cannot_omit_a_known_matched_order_to_claim_only_other_routes(tmp_path):
    raw, sample = twin(False)
    source = sample_match.publish(tmp_path, raw, sample) / "sample.json"
    view = json.loads(source.read_bytes())
    view["matched_matrix"] = {"checkout": [0, 0, 0], "other": [1, 0, 1]}
    source.write_text(json.dumps(view), encoding="utf8")
    assert sample_match.restore(tmp_path, raw)["reason"] == "invalid"
