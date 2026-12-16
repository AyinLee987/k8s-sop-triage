"""Keep synthetic coach assignments private in grading and fully visible to cost accounting."""

import json
from copy import deepcopy

import pytest
import test_make_grading_packet as packets
from test_coach_feedback import _tag
from test_endpoint_query import ADDRESS, BAD_IP, IP, OK, query
from test_feedback_grading_packet import published
from test_table_columns import _service
from test_tool_localization_query import _raw
from test_trajectory_cost import SECRET

from scripts import trajectory_cost as cost
from triage import coach_feedback as feedback
from triage import grading_feedback as grading

lab = packets.lab
_MODE = "coach_feedback_mode"
_COUNT = "coach_hint_count"
_VERSION = "tool-errors-v1"
_SCENARIO = {"app": "boutique", "bank": 4, "pool": "learn", "split": "dev"}


def _record(kind="table"):
    item = {"table": _service(), "jq": query(IP, err=BAD_IP), "clean": query(ADDRESS, OK)}[kind]
    raw = _raw([item])
    raw[_MODE] = _VERSION
    request = raw["messages"][2]["tool_calls"][0]
    reply = raw["messages"][3]
    if kind != "clean":
        note = feedback.hint(request, reply)
        assert note
        raw["messages"][3] = _tag(reply, note)
        raw["messages"][3]["token_count"] = 37
        raw["metadata"]["tokens"]["tools_tokens"] = 37
    return raw


def _row(count=1):
    return {_MODE: _VERSION, _COUNT: count, "dispatch": "synthetic", "prompt_version": "v4", "tool_calls": 1}


@pytest.mark.parametrize("kind,count", [("table", 1), ("jq", 1), ("clean", 0)])
def test_verified_counts_include_unexposed_learning_answers(kind, count):
    from triage import coach_experiment

    assert (coach_experiment.MODE, coach_experiment.COUNT, feedback.MODE) == (_MODE, _COUNT, _VERSION)
    raw, row = _record(kind), _row(count)
    before = deepcopy((raw, row))
    assert coach_experiment.check(raw, _VERSION) == (None, count)
    grading.check_plan({"prompt": "auto", _MODE: _VERSION}, [row], True)
    expected = {_MODE: _VERSION, _COUNT: count}
    assert grading.verified_assignment(raw) == grading.check_answer(raw, row, _SCENARIO) == expected
    grading.check_link(row, {**expected, "plan_known": True})
    with pytest.raises(ValueError):
        grading.check_answer(raw, _row(1 - count), _SCENARIO)
    assert (raw, row) == before


def test_joint_packet_separates_assignments_even_when_no_hint_was_shown(lab):
    packets.sample(lab)

    def register(kind):
        def configure(plan, row, answer):
            # Reuse the journal fixture, replacing its default cart assignment before it is sealed.
            del plan["cart_feedback_mode"], row["cart_feedback_mode"], row["cart_hint_count"]
            plan[_MODE] = row[_MODE] = _VERSION
            row[_COUNT] = int(kind != "clean")
            answer.clear()
            answer.update(_record(kind))
            row["total_tokens"] = answer["total_tokens"]
            row["tool_calls"] = len(answer["tool_calls"])

        return configure

    published(lab, "private-one", mutate=register("table"))
    published(lab, "private-zero", mutate=register("clean"))
    key, prompt = packets.build(lab, "unit,private-one,private-zero")
    groups = grading.groups(key)
    assert set(groups) == {grading.NONE, _VERSION}
    assert len(groups[grading.NONE]) == 1 and len(groups[_VERSION]) == 2
    assert grading.exposure(groups[_VERSION]) == {"runs_with_hints": 1, "verified_hints": 1}
    assert {v["tag"]: v[_COUNT] for v in groups[_VERSION].values()} == {"private-one": 1, "private-zero": 0}
    for marker in (_MODE, _COUNT, _VERSION, feedback.KEY, "private-one", "private-zero", "SYNTH_1", SECRET):
        assert marker not in prompt


@pytest.mark.parametrize("change", [{"pool": "test"}, {"split": "holdout"}, {"bank": 3}, {"app": "other"}])
def test_scenario_metadata_restricts_coaching_even_for_zero_exposure(change):
    with pytest.raises(ValueError):
        grading.check_answer(_record("clean"), _row(0), _SCENARIO | change)


@pytest.mark.parametrize(
    "damage", ["unknown", "wrong_prompt", "plan_count", "dispatch", "mixed", "bool", "missing"]
)
def test_a_feedback_plan_must_be_registered_and_match_every_index_row(damage):
    plan, row = {_MODE: _VERSION, "prompt": "v4"}, _row()
    if damage == "wrong_prompt":
        plan["prompt"] = "v3"
    elif damage == "plan_count":
        plan[_COUNT] = 1
    elif damage == "dispatch":
        del row["dispatch"]
    elif damage == "mixed":
        row["cart_feedback_mode"] = "other"
    elif damage == "bool":
        row[_COUNT] = True
    elif damage == "missing":
        del row[_COUNT]
    with pytest.raises(ValueError):
        grading.check_plan(plan, [_row(), row], damage != "unknown")


@pytest.mark.parametrize("damage", ["mode", "hint", "foreign", "count", "stale", "prompt"])
def test_damaged_receipts_are_rejected_by_both_grading_and_cost(tmp_path, damage):
    raw = _record()
    if damage == "mode":
        del raw[_MODE]
    elif damage == "hint":
        raw["messages"][3] = _raw([_service()])["messages"][3]
    elif damage == "foreign":
        raw["endpoint_hint_count"] = 0
    elif damage == "count":
        raw[_COUNT] = 1
    elif damage == "stale":
        raw["messages"][3] = _tag(_raw([_service()])["messages"][3], "private-wrong-hint")
    else:
        raw["prompt_version"] = "v3"
    path = tmp_path / cost.FILES[0]
    packets.write(path, raw)
    with pytest.raises(ValueError):
        grading.verified_assignment(raw)
    for mode in (None, "coach"):
        with pytest.raises(ValueError):
            cost.analyze(path, feedback=mode)


@pytest.mark.parametrize("kind", ["table", "jq"])
def test_cost_reads_the_exact_model_visible_bytes_including_the_hint(tmp_path, monkeypatch, capsys, kind):
    raw = _record(kind)
    path = tmp_path / cost.FILES[0]
    packets.write(path, raw)
    request = raw["messages"][2]["tool_calls"][0]
    reply = raw["messages"][3]
    clean, tagged = feedback.visible(request, reply)
    visible = reply["content"].encode("utf8")
    assert tagged and len(visible) > len(clean["content"].encode("utf8"))
    original_history = cost.history
    observed = []

    def capture(data):
        history = original_history(data)
        observed.append(history[3]["content"].encode("utf8"))
        return history

    monkeypatch.setattr(cost, "history", capture)
    report, rows = cost.analyze(path, feedback="coach")
    assert observed == [visible] and json.loads(path.read_bytes()) == raw
    (row,) = rows
    assert row["feedback_mode"] == _VERSION
    assert row["tokens_once"] == row["exposure"] == report["usage"]["tool_exposure"] == 37
    assert report["usage"]["total_tokens"] == raw["total_tokens"]
    assert report["feedback"] == {"mode": _VERSION, "runs_with_hints": 1, "verified_hints": 1}
    out = tmp_path / "cost"
    assert cost.main([str(path), "--feedback", "coach", "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["feedback"] == report["feedback"]
    exported = "".join((out / f).read_text(encoding="utf8") for f in ("report.md", "summary.json", "calls.csv"))
    for marker in (feedback.KEY, feedback.hint(request, clean), SECRET, "SYNTH_1", "Cannot index"):
        assert marker not in exported


def test_zero_exposure_stays_in_the_cost_denominator_and_plain_runs_cannot_join_it(tmp_path):
    for i, name in enumerate(cost.FILES):
        packets.write(tmp_path / name, _record("table" if i == 0 else "clean"))
    report, rows = cost.analyze(tmp_path, feedback="coach")
    assert report["runs"] == len(rows) == len(cost.FILES)
    assert report["feedback"] == {"mode": _VERSION, "runs_with_hints": 1, "verified_hints": 1}
    with pytest.raises(ValueError):
        cost.analyze(tmp_path)
    plain = _record("clean")
    del plain[_MODE]
    packets.write(tmp_path / cost.FILES[-1], plain)
    with pytest.raises(ValueError):
        cost.analyze(tmp_path, feedback="coach")
