"""Synthetic anchoring dispatches. The shared lab replaces lifecycle, settings and every model call."""

import json
from hashlib import sha256

import pytest
import test_pilot_failures

from scripts import anchoring_pilot as anchor
from triage import remediate, traffic_scope

lab = test_pilot_failures.lab
VERSIONS = {
    "traffic_scope": traffic_scope.CURRENT,
    "summary_revision": traffic_scope.SUMMARY_REVISION,
    "observation_revision": traffic_scope.OBSERVATION_REVISION,
}


def _run(lab, arm="base", ids="one"):
    answer = test_pilot_failures.ANSWER
    if arm == "m6":
        answer = dict(answer, result=json.dumps({"entities": [], "propagations": [], "symptoms_explained": []}))
    lab.replies.extend([(answer, 0)] * (2 if arm == "re" else 1))
    assert lab.invoke(arm, ids=ids) == 0
    assert not lab.replies
    return [json.loads(line) for line in (lab.anchor / "runs.jsonl").read_bytes().splitlines()]


def _store(lab, row, answer=None):
    if answer is not None:
        path = lab.anchor / f"one-{row['arm']}-r1.json"
        path.write_text(json.dumps(answer), encoding="utf-8")
        row["answer_sha256"] = sha256(path.read_bytes()).hexdigest()
    (lab.anchor / "runs.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")


def _cannot_extend(lab, arm="base"):
    before = {path.name: path.read_bytes() for path in lab.anchor.iterdir()}
    with pytest.raises(SystemExit, match="incompatible"):
        lab.invoke(arm, ids="two,one")
    assert lab.injected == lab.resets == ["one"]
    assert before == {path.name: path.read_bytes() for path in lab.anchor.iterdir()}


@pytest.mark.parametrize("arm", ["base", "m2", "m6", "re", "m5"])
def test_current_rows_can_resume_and_extend(lab, monkeypatch, arm):
    if arm == "m5":
        reviews = iter([("check", 2), ('{"verdict":"accept"}', 3)] * 2)
        monkeypatch.setattr(anchor, "ask_reviewer", lambda *args: next(reviews))
    first, = _run(lab, arm)
    assert first["before"]["seconds_basis"] == traffic_scope.POLL_WAIT
    for key, value in VERSIONS.items():
        assert first[key] == first["before"][key] == value
    kept, second = _run(lab, arm, ids="one,two")
    assert first == kept and second["scenario"] == "two"
    assert lab.invoke(arm) == 0
    assert lab.injected == lab.resets == ["one", "two"]


@pytest.mark.parametrize("field", [*VERSIONS, "seconds_basis"])
def test_new_missing_measurement_marker_stops_before_model(lab, monkeypatch, field):
    sample = dict(remediate.observe())
    del sample[field]
    monkeypatch.setattr(remediate, "observe", lambda *a, **kw: sample)
    with pytest.raises(SystemExit, match="incompatible anchoring observation"):
        lab.invoke("base")
    assert not lab.calls and lab.injected == lab.resets == ["one"]


@pytest.mark.parametrize("field", VERSIONS)
@pytest.mark.parametrize("where", ["settings", "before"])
@pytest.mark.parametrize("replacement", [None, "other"])
def test_missing_or_mixed_markers_block_all_new_work(lab, field, where, replacement):
    row, = _run(lab)
    target = row if where == "settings" else row["before"]
    if replacement is None:
        del target[field]
    else:
        target[field] = replacement
    _store(lab, row)
    _cannot_extend(lab)


@pytest.mark.parametrize("basis", [None, traffic_scope.ELAPSED, traffic_scope.SINCE])
def test_matching_versions_cannot_substitute_a_different_clock(lab, basis):
    row, = _run(lab)
    row["before"]["seconds_basis"] = basis
    _store(lab, row)
    _cannot_extend(lab)


@pytest.mark.parametrize("arm", ["base", "re"])
def test_rehashed_answer_from_older_display_still_conflicts(lab, arm):
    row, = _run(lab, arm)
    answer = json.loads((lab.anchor / f"one-{arm}-r1.json").read_bytes())
    old = dict(row["before"], summary_revision=traffic_scope.PAGE_SUMMARY)
    del old["seconds_basis"]
    assert remediate.consistent_observation(old)
    if arm == "re":
        answer["before"] = old
    else:
        answer["prompt"] = answer["prompt"].replace(remediate.describe(row["before"]), remediate.describe(old))
    _store(lab, row, answer)
    _cannot_extend(lab, arm)


def test_unregistered_historical_run_can_be_viewed_but_never_extended(lab):
    row, = _run(lab)
    answer = json.loads((lab.anchor / "one-base-r1.json").read_bytes())
    for field in VERSIONS:
        del row[field]
    current = remediate.describe(row["before"])
    row["before"]["summary_revision"] = traffic_scope.PAGE_SUMMARY
    del row["before"]["seconds_basis"]
    answer["prompt"] = answer["prompt"].replace(current, remediate.describe(row["before"]))
    _store(lab, row, answer)
    original = (lab.anchor / "runs.jsonl").read_bytes()
    assert lab.invoke("base", ids="one") == 0
    assert (lab.anchor / "runs.jsonl").read_bytes() == original
    _cannot_extend(lab)


def test_duplicate_settings_cannot_hide_an_old_version(lab):
    _run(lab)
    path = lab.anchor / "runs.jsonl"
    path.write_bytes(b'{"summary_revision":"old",' + path.read_bytes()[1:])
    _cannot_extend(lab)


@pytest.mark.parametrize("empty", [True, False])
def test_lost_index_never_reopens_a_tag_for_an_unrelated_job(lab, empty):
    _run(lab)
    path = lab.anchor / "runs.jsonl"
    if empty:
        path.write_bytes(b"")
    else:
        path.unlink()
    with pytest.raises(SystemExit, match="index"):
        lab.invoke("base", ids="two")
    assert lab.injected == lab.resets == ["one"]
    assert path.exists() == empty


def test_incompatible_answer_stops_before_second_job_and_preserves_usage(lab, monkeypatch):
    ask = anchor.ask_agent

    def old_prompt(prompt, *args):
        return ask("older question", *args)

    monkeypatch.setattr(anchor, "ask_agent", old_prompt)
    lab.replies.append((test_pilot_failures.ANSWER, 0))
    assert lab.invoke("base") == 1
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    assert row["error"] == "incompatible_anchoring_output"
    assert row["total_tokens"] == test_pilot_failures.ANSWER["total_tokens"]
    assert lab.injected == lab.resets == ["one"]
    _cannot_extend(lab)


@pytest.mark.parametrize("arm", ["re", "m5"])
@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("where", ["returned", "saved", "missing"])
def test_wrong_question_stops_at_the_actual_paid_stage(lab, monkeypatch, arm, stage, where):
    ask = anchor.ask_agent

    def mismatch(prompt, out, *args):
        data = ask(prompt, out, *args)
        if len(lab.calls) == stage:
            if where == "missing":
                del data["prompt"]
            else:
                data["prompt"] += "Altered instructions"
            if where != "returned":
                out.write_text(json.dumps(data), encoding="utf-8")
                data["prompt"] = prompt
        return data

    monkeypatch.setattr(anchor, "ask_agent", mismatch)
    if stage == 2 and arm == "m5":
        replies = iter([("check", 2), ('{"verdict":"reinvestigate"}', 3)])
        monkeypatch.setattr(anchor, "ask_reviewer", lambda *args: next(replies))
    lab.replies.extend((dict(test_pilot_failures.ANSWER, total_tokens=count), 0) for count in (11, 13)[:stage])
    assert lab.invoke(arm) == 1
    assert len(lab.calls) == stage and not lab.reviewers
    assert lab.injected == lab.resets == ["one"]
    expected = 11 if stage == 1 else 24 + (5 if arm == "m5" else 0)
    row = json.loads((lab.anchor / "runs.jsonl").read_bytes())
    final = json.loads((lab.anchor / f"one-{arm}-r1.json").read_bytes())
    failed = json.loads((lab.anchor / f"one-{arm}-r1-a{stage}.json").read_bytes())
    assert row["error"] == final["error"] == failed["error"] == "incompatible_anchoring_output"
    assert row["total_tokens"] == final["total_tokens"] == expected
    assert failed["total_tokens"] == (11 if stage == 1 else 13)
    assert row["usage_incomplete"] and row["root_causes"] is None
    assert "result" not in final and "result" not in failed and "prompt" not in failed
    _cannot_extend(lab, arm)


@pytest.mark.parametrize("arm", ["base", "re"])
def test_crlf_is_the_only_prompt_normalization(lab, monkeypatch, arm):
    ask = anchor.ask_agent

    def crlf(prompt, *args):
        return ask(prompt.replace("\n", "\r\n"), *args)

    monkeypatch.setattr(anchor, "ask_agent", crlf)
    _run(lab, arm)
    assert lab.invoke(arm, ids="one") == 0
    assert lab.injected == ["one"]


@pytest.mark.parametrize("stage", [1, 2])
@pytest.mark.parametrize("change", ["prompt", "result", "missing"])
def test_combined_answer_cannot_hide_changed_stage_on_resume(lab, stage, change):
    _run(lab, "re")
    path = lab.anchor / f"one-re-r1-a{stage}.json"
    if change == "missing":
        path.unlink()
    else:
        data = json.loads(path.read_bytes())
        data[change] += " "
        path.write_text(json.dumps(data), encoding="utf-8")
    _cannot_extend(lab, "re")


def test_historical_combined_answer_does_not_require_stage_files_for_read_only(lab):
    row, = _run(lab, "re")
    for field in VERSIONS:
        del row[field]
    final = json.loads((lab.anchor / "one-re-r1.json").read_bytes())
    del final["stage_prompt_sha256"]
    for stage in [1, 2]:
        (lab.anchor / f"one-re-r1-a{stage}.json").unlink()
    _store(lab, row, final)
    assert lab.invoke("re", ids="one") == 0
    _cannot_extend(lab, "re")
