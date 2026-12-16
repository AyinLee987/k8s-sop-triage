"""Only verified cart exposure belongs in the private grading key. Use temporary synthetic batches."""

import json
from copy import deepcopy

import pytest
import test_make_grading_packet as packets
from test_cart_experiment import tagged

from triage import cart_experiment, cart_feedback
from triage.batch_journal import Journal
from triage.grading import packet_id

lab = packets.lab
MODE, COUNT = cart_experiment.MODE, cart_experiment.COUNT
REV = cart_feedback.MODE


def _read(path):
    return json.loads(path.read_bytes())


def _question(root, **changes):
    # The lab fixture writes synthetic JSON to its temporary scenario path.
    path = root / "scenarios/boutique_v4.yaml"
    (question,) = _read(path)
    question.update(changes)
    packets.write(path, [question])


def _answer(hints=True):
    if hints:
        data = tagged()
        data.update(prompt_tokens=198, total_tokens=220)
        return data
    return {
        MODE: REV,
        "prompt_version": "v4",
        "messages": [{"role": "assistant", "content": "synthetic answer"}],
        "result": "synthetic answer",
        "tool_calls": [],
        "num_llm_calls": 1,
        "total_tokens": 220,
    }


def published(root, tag="cart", *, hints=True, mutate=None, planned_repeats=1):
    """Register and publish one synthetic Q-r1.json, returning the batch directory."""
    _question(root, app="boutique", bank=4, pool="learn", split="dev")
    folder = root / "results/holmes_batch" / tag
    plan = {"ids": ["Q"], "shards": 1, "prompt": "auto", MODE: REV}
    answer = _answer(hints)
    row = {
        "scenario": "Q",
        "repeat": 1,
        "cluster": "local",
        "exit": 0,
        "prompt_version": "v4",
        "answer_file": (folder / "Q-r1.json").relative_to(root).as_posix(),
        "tool_calls": len(answer["tool_calls"]),
        "total_tokens": 220,
        MODE: REV,
        COUNT: int(hints),
    }
    # Apply defects *before* sealing to test semantic validation independently of hashes.
    if mutate:
        mutate(plan, row, answer)
    journal = Journal(folder)
    with journal.exclusive(1):
        journal.configure(plan, [], 1, planned_repeats=planned_repeats)
        ticket = journal.reserve(("Q", 1), "local", False)
        row["dispatch"] = ticket
        attempt = journal.directory / "attempts" / ticket / "Q-r1.json"
        packets.write(attempt, answer)
        journal.stage(1, row, attempt)
        journal.publish(1, {("Q", 1)}, [], folder / "runs.jsonl")
    return folder


@pytest.mark.parametrize("hints", [True, False])
def test_combined_packet_keeps_exposure_private_and_binds_it_to_the_packet_id(lab, hints):
    packets.sample(lab)
    published(lab, "private-treatment", hints=hints)
    key, prompt = packets.build(lab, "unit,private-treatment")
    assert set(key) == {"Q-A", "Q-B"}
    by_tag = {entry["tag"]: entry for entry in key.values()}
    ordinary, treated = by_tag["unit"], by_tag["private-treatment"]
    assert set(ordinary) == {
        "tag",
        "repeat",
        "cluster",
        "answer_file",
        "answer_sha256",
        "plan_known",
        "index_sha256",
        "cause_ids",
        "cause_decidable",
        "reference_sha256",
        "packet_id",
    }
    assert set(treated) == {*ordinary, MODE, COUNT, "plan_sha256"}
    assert treated[MODE] == REV and treated[COUNT] == int(hints) and type(treated[COUNT]) is int
    assert treated["plan_known"] is True and ordinary["plan_known"] is False
    receipt = packet_id(key)
    assert {link["packet_id"] for link in key.values()} == {receipt}
    assert receipt in prompt and "plain answer 1" in prompt and _answer(hints)["result"] in prompt
    for private in (MODE, REV, COUNT, "private-treatment", cart_feedback.KEY, cart_feedback._HINTS["ping"]):
        assert private not in prompt
    for field, value in ((MODE, "other"), (COUNT, 1 - int(hints))):
        altered = deepcopy(key)
        treatment = next(item for item in altered.values() if MODE in item)
        treatment[field] = value
        assert packet_id(altered) != receipt


@pytest.mark.parametrize("changes", [{"pool": "test"}, {"pool": "val"}, {"pool": None}, {"split": "holdout"}])
def test_nonlearning_question_cannot_acquire_feedback_provenance(lab, changes):
    published(lab, hints=False)
    _question(lab, **changes)
    packets.rejected(lab, "cart")


def test_unjournaled_claim_does_not_prove_that_feedback_was_enabled(lab):
    folder = packets.sample(lab, "cart")
    _question(lab, app="boutique", bank=4, pool="learn", split="dev")
    row = _read(folder / "runs.jsonl")
    row.update({MODE: REV, COUNT: 1}, prompt_version="v4", tool_calls=1, total_tokens=220)
    packets.write(folder / "Q-r1.json", _answer())
    packets.write(folder / "runs.jsonl", row)
    packets.rejected(lab, "cart")


@pytest.mark.parametrize("problem", ["no_target", "unknown_prior", "missing_repeat"])
def test_experiment_needs_known_and_complete_repeat_coverage(lab, problem):
    target = {"no_target": None, "unknown_prior": 1, "missing_repeat": 2}[problem]
    folder = published(lab, planned_repeats=target)
    if problem == "unknown_prior":
        path = folder / ".batch/plan.json"
        packets.write(path, {**_read(path), "prior_plan_unknown": True})
    packets.rejected(lab, "cart")


@pytest.mark.parametrize(
    "defect",
    [
        "plan_missing_mode",
        "plan_foreign_mode",
        "index_missing_mode",
        "index_foreign_mode",
        "index_missing_count",
        "index_bool_count",
        "index_wrong_count",
        "index_wrong_tool_count",
        "index_wrong_prompt",
        "answer_missing_mode",
        "answer_wrong_mode",
        "answer_wrong_prompt",
        "answer_self_report",
        "answer_obsolete_hint",
        "answer_body_mismatch",
        "answer_missing_history",
    ],
)
def test_matching_journal_hashes_do_not_certify_inconsistent_receipts(lab, defect):
    def mutate(plan, row, data):
        if defect == "plan_missing_mode":
            del plan[MODE]
        elif defect == "plan_foreign_mode":
            plan[MODE] = "other"
        elif defect == "index_missing_mode":
            del row[MODE]
        elif defect == "index_foreign_mode":
            row[MODE] = "other"
        elif defect == "index_missing_count":
            del row[COUNT]
        elif defect == "index_bool_count":
            row[COUNT] = True
        elif defect == "index_wrong_count":
            row[COUNT] = 0
        elif defect == "index_wrong_tool_count":
            row["tool_calls"] = 2
        elif defect == "index_wrong_prompt":
            row["prompt_version"] = "v3"
        elif defect == "answer_missing_mode":
            del data[MODE]
        elif defect == "answer_wrong_mode":
            data[MODE] = "other"
        elif defect == "answer_wrong_prompt":
            data["prompt_version"] = "v3"
        elif defect == "answer_self_report":
            data[COUNT] = 1
        elif defect == "answer_obsolete_hint":
            reply = data["messages"][1]
            reply["content"] = reply["content"].replace(cart_feedback._HINTS["ping"], "old hint")
        elif defect == "answer_body_mismatch":
            data["tool_calls"][0]["result"]["data"] += " "
        else:
            del data["messages"]

    published(lab, mutate=mutate)
    packets.rejected(lab, "cart")


@pytest.mark.parametrize("history", ["messages", "conversation_history"])
def test_ordinary_index_cannot_hide_a_feedback_header_after_stripping_the_mode(lab, history):
    folder = packets.sample(lab)
    data = _answer()
    del data[MODE]
    data[history] = data.pop("messages")
    packets.write(folder / "Q-r1.json", data)
    packets.rejected(lab)


@pytest.mark.parametrize("where", ["answer", "index"])
def test_even_a_zero_count_marker_is_incompatible_with_ordinary_grading(lab, where):
    folder = packets.sample(lab)
    path = folder / ("Q-r1.json" if where == "answer" else "runs.jsonl")
    packets.write(path, {**_read(path), COUNT: 0})
    packets.rejected(lab)


@pytest.mark.parametrize("where", ["answer", "index"])
def test_postpublication_edits_reject_the_whole_combined_packet(lab, where):
    packets.sample(lab)
    folder = published(lab)
    path = folder / ("Q-r1.json" if where == "answer" else "runs.jsonl")
    packets.write(path, {**_read(path), "total_tokens": 221})
    packets.rejected(lab, "unit,cart")


@pytest.mark.parametrize("survivor", ["plan", "index", "answer"])
def test_experiment_with_no_calls_cannot_be_reclassified_by_dropping_markers(lab, survivor):
    def strip(plan, row, data):
        if survivor != "plan":
            del plan[MODE]
        if survivor != "index":
            del row[MODE], row[COUNT]
        if survivor != "answer":
            del data[MODE]

    published(lab, hints=False, mutate=strip)
    packets.rejected(lab, "cart")


def test_single_file_preserves_the_original_answer_and_hash_contract(lab):
    from hashlib import sha256

    answer = packets.sample(lab) / "Q-r1.json"
    assert packets.packet._answer(answer) == ("plain answer 1", sha256(answer.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="incomplete batch"):
        packets.packet._answer(answer, row={})
    with pytest.raises(ValueError, match="incomplete batch"):
        packets.packet._answer(answer, scenario={})


@pytest.mark.parametrize("hints", [True, False])
def test_single_file_cannot_bypass_feedback_checks(lab, hints):
    folder = published(lab, hints=hints)
    with pytest.raises(ValueError, match="feedback"):
        packets.packet._answer(folder / "Q-r1.json")
    key, _ = packets.build(lab, "cart")
    assert key["Q-A"][COUNT] == int(hints)
