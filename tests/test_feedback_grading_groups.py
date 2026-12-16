"""Joint blind grading, separate feedback arms. No real grades, records, models or tools."""

import json

import pytest
import test_make_grading_packet as packets
from test_endpoint_feedback import CASES, archived
from test_feedback_grading_packet import COUNT, MODE, REV, published
from test_log_arguments import broken, trace

from scripts import compare_grades as compare
from triage import (
    endpoint_experiment,
    endpoint_feedback,
    grading_feedback,
    log_arguments,
)
from triage.grading import packet_id

lab = packets.lab
PLAIN = grading_feedback.NONE


@pytest.fixture(autouse=True)
def _repo(lab, monkeypatch):
    monkeypatch.setattr(compare, "REPO", lab)


def _read(path):
    return json.loads(path.read_bytes())


def _grade(root, key, name="first", fail=()):
    rows = []
    for code, link in key.items():
        passed = link["tag"] not in fail
        causes = [
            {
                "cause": cause,
                "location": "对",
                "mechanism": "对" if passed else "没定",
                "fate": "找到" if passed else "机制没定",
            }
            for cause in link["cause_ids"]
        ]
        rows.append(
            {
                "run": code,
                "causes": causes,
                "extra": [],
                "extra_count": 0,
                "pass": passed,
                "strict_pass": passed,
                "verdict": "通过" if passed else "部分",
                "json_ok": True,
            }
        )
    path = root / "blind" / f"{name}.json"
    packets.write(path, {"packet_id": packet_id(key), "runs": rows})
    return str(path)


def _control(root, total=110):
    folder = packets.sample(root)
    index = folder / "runs.jsonl"
    packets.write(index, {**_read(index), "total_tokens": total})
    return folder


def _both(root, *, total=110, hints=True):
    _control(root, total)
    published(root, hints=hints)
    key, _ = packets.build(root, "unit,cart")
    return key


def _report(capsys, *args):
    capsys.readouterr()
    compare.main(list(args))
    return capsys.readouterr().out


def _reject(capsys, *args):
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        compare.main(list(args))
    streams = capsys.readouterr()
    assert stop.value.code == 2 and streams.out == ""
    assert "unexpected-private-value" not in streams.err


@pytest.mark.parametrize("hints", [False, True])
def test_unknown_usage_and_disagreements_are_local_to_each_group(lab, capsys, hints):
    key = _both(lab, total=None, hints=hints)
    first, second = _grade(lab, key), _grade(lab, key, "second", fail={"cart"})
    # Comparison cannot rely on reading answers after the packet is sealed.
    for link in key.values():
        (lab / link["answer_file"]).unlink()
    text = _report(capsys, first, second)
    assert text.count("== feedback group") == 2
    assert text.count("common runs 1") == 2 and "common runs 2" not in text
    assert text.count("pass agree 1/1") == text.count("pass agree 0/1") == 1
    assert f"Verified hints {int(hints)} across {int(hints)}/1 runs." in text
    assert text.count("tokens per pass unknown") == 2
    assert text.count("total 220") == 2 and text.count("total unknown") == 2
    assert "tokens per pass 220.00" in text and "n/a (zero passes)" in text


def test_hint_count_is_an_outcome_and_does_not_select_the_group(lab, capsys):
    _control(lab)
    published(lab, "visible-one")
    published(lab, "visible-zero", hints=False)
    key, _ = packets.build(lab, "unit,visible-one,visible-zero")
    first = _grade(lab, key, fail={"visible-one"})
    text = _report(capsys, first)
    assert text.count("== feedback group") == 2 and "Verified hints 1 across 1/2 runs." in text
    assert "tokens per pass 440.00 (total 440)" in text and "tokens per pass 110.00 (total 110)" in text
    assert "total 550" not in text and "runs 3  pass" not in text
    raw = _report(capsys, first, "--bounds-only")
    assert all(word not in raw for word in ("Q-A", "visible-one", "visible-zero", "tokens", "sha256", "220"))
    result = json.loads(raw)
    assert list(result) == ["feedback_groups"]
    groups = result["feedback_groups"]
    assert set(groups) == {PLAIN, REV} and "verified_hints" not in groups[PLAIN]
    assert groups[PLAIN]["runs"] == groups[PLAIN]["pass_min"] == 1
    assert groups[REV]["runs"] == 2 and groups[REV]["recorded_pass"] == 1
    assert groups[REV]["verified_hints"] == groups[REV]["runs_with_hints"] == 1


def test_single_experiment_is_named_even_without_hints(lab, capsys):
    published(lab, hints=False)
    key, _ = packets.build(lab, "cart")
    first = _grade(lab, key)
    assert f"== feedback group {REV}" in _report(capsys, first)
    groups = json.loads(_report(capsys, first, "--bounds-only"))["feedback_groups"]
    assert list(groups) == [REV]
    assert groups[REV]["runs"] == 1 and groups[REV]["verified_hints"] == 0


def test_single_ordinary_packet_retains_existing_shapes(lab, capsys):
    _control(lab)
    key, _ = packets.build(lab)
    first = _grade(lab, key)
    assert "feedback group" not in _report(capsys, first)
    result = json.loads(_report(capsys, first, "--bounds-only"))
    assert result["runs"] == 1 and "feedback_groups" not in result


@pytest.mark.parametrize("bounds", [False, True])
@pytest.mark.parametrize(
    "defect",
    ["erased", "foreign", "count", "bool", "no_count", "no_plan", "wrong_plan", "legacy", "other_mode"],
)
def test_resealing_cannot_reassign_a_completed_run_to_another_group(lab, capsys, defect, bounds):
    key = _both(lab)
    treated = next(link for link in key.values() if link["tag"] == "cart")
    if defect == "erased":
        del treated[MODE], treated[COUNT]
    elif defect == "foreign":
        treated[MODE] = "unexpected-private-value"
    elif defect == "count":
        treated[COUNT] = 0
    elif defect == "bool":
        treated[COUNT] = True
    elif defect == "no_count":
        del treated[COUNT]
    elif defect == "no_plan":
        treated["plan_known"] = False
    elif defect == "wrong_plan":
        path = lab / "results/holmes_batch/cart/.batch/plan.json"
        record = _read(path)
        del record["plan"][MODE]
        packets.write(path, record)
    elif defect == "other_mode":
        treated[grading_feedback.LOG] = "unexpected-private-value"
    else:
        for entry in key.values():
            for field in ("packet_id", "index_sha256", "reference_sha256", "plan_known", "cause_decidable"):
                del entry[field]
            entry.pop("plan_sha256", None)
    first = _grade(lab, key)
    if defect == "legacy":
        packets.write(lab / "blind/first.json", {"runs": _read(lab / "blind/first.json")["runs"]})
    else:
        receipt = packet_id(key)
        for entry in key.values():
            entry["packet_id"] = receipt
    packets.write(lab / "blind/blind_key.json", key)
    _reject(capsys, first, *(["--bounds-only"] if bounds else []))


@pytest.mark.parametrize("bounds", [False, True])
def test_old_unsealed_key_cannot_hide_a_zero_hint_group(lab, capsys, bounds):
    key = _both(lab, hints=False)
    first = _grade(lab, key)
    for entry in key.values():
        for field in (
            "packet_id",
            "index_sha256",
            "reference_sha256",
            "plan_sha256",
            "plan_known",
            "cause_decidable",
            MODE,
            COUNT,
        ):
            entry.pop(field, None)
    packets.write(lab / "blind/blind_key.json", key)
    packets.write(lab / "blind/first.json", {"runs": _read(lab / "blind/first.json")["runs"]})
    _reject(capsys, first, *(["--bounds-only"] if bounds else []))


@pytest.mark.parametrize("field", ["messages", "conversation_history"])
def test_residual_log_hint_only_counts_in_the_tool_error(field):
    data = trace(later=[])
    messages = data.pop("messages")
    data[field] = messages
    hint = log_arguments.hint(log_arguments.diagnose(broken()))
    messages[1]["content"] += hint
    assert log_arguments.marked(data)
    with pytest.raises(ValueError, match="feedback"):
        grading_feedback.check_answer(data, {}, {})
    messages[1]["role"] = "assistant"
    assert not log_arguments.marked(data)
    messages[1].update(role="tool", content=hint)
    assert not log_arguments.marked(data)


def test_endpoint_log_cart_and_ordinary_are_four_different_groups(lab, capsys):
    def endpoint(plan, row, answer):
        for target in (plan, row):
            del target[MODE]
            target[endpoint_experiment.MODE] = endpoint_feedback.MODE
        row[endpoint_experiment.COUNT] = row.pop(COUNT)
        answer.clear()
        answer.update(archived(CASES[0][0]), prompt_version="v4", total_tokens=220)
        row["tool_calls"] = len(answer["tool_calls"])

    def logs(plan, row, answer):
        for target in (plan, row, answer):
            del target[MODE]
            target[grading_feedback.LOG] = grading_feedback.log_arguments.HINT_MODE
        del row[COUNT]

    _control(lab)
    published(lab)
    published(lab, "slices", mutate=endpoint)
    published(lab, "logs", hints=False, mutate=logs)
    key, prompt = packets.build(lab, "unit,cart,logs,slices")
    first = _grade(lab, key)
    text = _report(capsys, first)
    assert text.count("== feedback group") == 4 and text.count("Verified hints 1 across 1/1 runs.") == 2
    groups = json.loads(_report(capsys, first, "--bounds-only"))["feedback_groups"]
    assert set(groups) == {PLAIN, REV, endpoint_feedback.MODE, grading_feedback.log_arguments.HINT_MODE}
    assert "verified_hints" not in groups[grading_feedback.log_arguments.HINT_MODE]
    assert all(group["runs"] == 1 and mode not in prompt for mode, group in groups.items())


def test_programmatic_summaries_do_not_pool_different_assignments(lab, capsys):
    key = _both(lab)
    grades, key = compare.load(_grade(lab, key))
    usage = compare.tokens(key)
    capsys.readouterr()
    with pytest.raises(ValueError, match="separate feedback"):
        compare.score_bounds(grades, key)
    with pytest.raises(ValueError, match="separate feedback"):
        compare.compare(grades, grades, key=key)
    with pytest.raises(ValueError, match="separate feedback"):
        compare.summary(grades, usage, key)
    assert not capsys.readouterr().out
