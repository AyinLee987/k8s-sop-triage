"""A real journal and blind packet in a temporary synthetic V4 checkout."""

import json
from pathlib import Path

import pytest
import test_feedback_pair_inputs as source
import test_v4_inputs as inputs
from test_grading_usage_binding import read

from scripts import compare_grades, feedback_pairs, make_grading_packet
from triage import boutique_noise, grading, v4_inputs
from triage.v4_inputs import PLAN, RECEIPT

lab, packet_lab = source.lab, source.packet_lab
BANK = "scenarios/boutique_v4.yaml"


@pytest.fixture
def shop(lab):
    inputs.write_inputs(lab, network_ids=("Q",))
    questions = read(lab / BANK)
    questions[0].update(inject=inputs.case("Q")["inject"], settle_s=0)
    source.packets.write(lab / BANK, questions)
    return lab


def publish(root, tag="unit", policy=source.NONE, *, noise="none", defect=None, repeats=1):
    """Seal each deliberate mismatch before the journal hashes the attempt and index."""
    assert make_grading_packet.REPO == root
    catalog = inputs.catalog()
    binding = v4_inputs.capture(root, make_grading_packet.scenario_keys(), ["Q"], noise, catalog)
    plan = {"noise": noise, PLAN: binding}
    if noise != "none":
        plan[boutique_noise.VERSION_FIELD] = boutique_noise.VERSION
    if defect in ("extra_raw", "extra_index", "extra_both"):
        del plan[PLAN]
    write = source.packets.write

    def index(row):
        draw = boutique_noise.choose(noise, "Q", row["repeat"], catalog, boutique=True)
        if defect == "other_draw":
            draw = ["old_oomkill"] if draw != ["old_oomkill"] else ["failing_job"]
        row["noise"] = draw
        if noise != "none":
            row[boutique_noise.VERSION_FIELD] = boutique_noise.VERSION
        if defect not in ("extra_raw", "missing_index"):
            row[RECEIPT] = v4_inputs.job(binding, "Q", draw)
        if defect == "wrong_both":
            row[RECEIPT] = "b" * 64

    def archive(path, raw):
        assert path.parent.parent.name == "attempts" and root in path.parents
        if defect not in ("extra_index", "missing_raw"):
            raw[RECEIPT] = v4_inputs.job(binding, "Q", raw["noise"])
        if defect in ("wrong_raw", "wrong_both"):
            raw[RECEIPT] = "b" * 64
        if defect == "null_raw":
            raw[RECEIPT] = None
        write(path, raw)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(source.packets, "write", archive)
        return source.publish(root, tag, policy, plan=plan, row=index, repeats=repeats)


@pytest.mark.parametrize("noise", ["none", "random", "old_oomkill,failing_job"])
def test_packet_uses_the_checked_question_and_saved_assignment_without_environment_files(
    shop, monkeypatch, noise
):
    folder = publish(shop, noise=noise, repeats=2)
    config = read(folder / ".batch/plan.json")
    rows = [json.loads(line) for line in (folder / "runs.jsonl").read_bytes().splitlines()]
    binding = config["plan"][PLAN]
    assert grading.coverage_config(folder, rows) == config
    for name in (inputs.BASE, inputs.AMBIENT, inputs.injector("Q"), inputs.SHARED, *inputs.NOISE.values()):
        (shop / name).unlink()

    def forbid(*args, **kwargs):
        pytest.fail("unexpected checkout fingerprint read")

    monkeypatch.setattr(v4_inputs, "capture", forbid)
    key, prompt = source.packets.build(shop)
    assert len(key) == 2
    assert {link["plan_sha256"] for link in key.values()} == {grading.plan_digest(config)}
    private = [PLAN, RECEIPT, *binding["cases"]["Q"].values(), *(row[RECEIPT] for row in rows)]
    private.extend(row["sha256"] for row in binding["noise"])
    for token in private:
        assert token not in prompt and token not in json.dumps(key)
    assert "private-manifest" not in prompt and "private-catalog" not in prompt


@pytest.mark.parametrize(
    "defect",
    [
        "missing_raw",
        "wrong_raw",
        "null_raw",
        "missing_index",
        "wrong_both",
        "extra_raw",
        "extra_index",
        "extra_both",
        "other_draw",
    ],
)
def test_sealed_mismatches_are_rejected_even_with_valid_artifact_hashes(shop, defect, capsys):
    folder = publish(shop, noise="random", defect=defect)
    row = read(folder / "runs.jsonl")
    if defect in ("missing_index", "wrong_both", "extra_index", "extra_both", "other_draw"):
        with pytest.raises(ValueError):
            grading.coverage_config(folder, [row])
    else:
        assert grading.coverage_config(folder, [row])
    source.packets.rejected(shop)
    out = capsys.readouterr()
    assert "private-response" not in out.err + out.out
    if RECEIPT in row:
        assert row[RECEIPT] not in out.err + out.out


@pytest.mark.parametrize("change", ["main", "second", "symptom", "typed", "setup"])
def test_same_id_changed_definition_cannot_replace_the_grading_standard(shop, change):
    publish(shop)
    items = read(shop / BANK)
    question = items[0]
    if change == "main":
        question["answer"]["object"]["name"] = "new-store"
    elif change == "second":
        question["answer"]["also"][0]["explanation"] = "another explanation"
    elif change == "symptom":
        question["symptom"] = "revised symptom"
    elif change == "typed":
        question["settle_s"] = False
    else:
        question["inject"] = []
    source.packets.write(shop / BANK, items)
    source.packets.rejected(shop)


def test_unrelated_definition_and_mapping_order_do_not_break_grading(shop):
    publish(shop)
    first, second = read(shop / BANK)
    second["answer"]["object"]["name"] = "new-site"
    source.packets.write(shop / BANK, [second, dict(reversed(first.items()))])
    assert set(source.packets.build(shop)[0]) == {"Q-A"}


@pytest.mark.parametrize(
    "damage", ["unknown", "legacy", "no_target", "null", "unplanned_case", "bad_population"]
)
def test_coverage_requires_a_known_target_and_matching_population(shop, damage):
    folder = publish(shop)
    path = folder / ".batch/plan.json"
    config = read(path)
    plan = config["plan"]
    if damage == "unknown":
        config["prior_plan_unknown"] = True
    elif damage == "legacy":
        config["legacy"] = {"old": {}}
    elif damage == "no_target":
        del config["planned_repeats"]
    elif damage == "null":
        plan[PLAN] = None
    elif damage == "unplanned_case":
        plan[PLAN]["cases"]["R"] = plan[PLAN]["cases"]["Q"]
    else:
        plan["noise"] = "random"
    source.packets.write(path, config)
    with pytest.raises(ValueError):
        grading.coverage_config(folder, [read(folder / "runs.jsonl")])


@pytest.mark.parametrize("failed", [False, True])
def test_unbound_or_failed_rows_cannot_have_even_a_null_receipt(shop, failed):
    folder = publish(shop) if failed else source.publish(shop, "old", source.NONE)
    row = read(folder / "runs.jsonl")
    if failed:
        row.update(error="pilot_timeout", exit=None)
        del row[RECEIPT], row["answer_sha256"]
        with pytest.raises(ValueError):
            grading.coverage_config(folder, [row])
    else:
        assert grading.coverage_config(folder, [row])
    plan = read(folder / ".batch/plan.json")["plan"]
    binding = v4_inputs.registered(plan)
    assert v4_inputs.check_row(binding, plan["noise"], row) is None
    for claim in (None, "a" * 64):
        damaged = {**row, RECEIPT: claim}
        with pytest.raises(ValueError):
            v4_inputs.check_row(binding, plan["noise"], damaged)
        with pytest.raises(ValueError):
            grading.coverage_config(folder, [damaged])


def test_unbound_legacy_answers_are_readable_but_one_bound_answer_requires_plan_context(shop):
    folder = source.publish(shop, "old", source.NONE)
    assert make_grading_packet._answer(folder / "Q-r1.json")[0] == "private-response-1"
    assert set(source.packets.build(shop, "old")[0]) == {"Q-A"}
    bound = publish(shop, "new")
    with pytest.raises(ValueError):
        make_grading_packet._answer(bound / "Q-r1.json")


@pytest.mark.parametrize("variant", ["same", "different_manifest", "legacy"])
def test_blind_pairing_checks_plan_identity_without_opening_question_or_answers(shop, monkeypatch, variant):
    publish(shop, "base")
    if variant == "legacy":
        source.publish(shop, "coach", source.V2)
    else:
        if variant == "different_manifest":
            (shop / inputs.BASE).write_bytes(b"changed release")
        publish(shop, "coach", source.V2)
    path = source.packet(shop, "base", "coach")
    banned = {shop / BANK, *(shop / "results/holmes_batch" / tag / "Q-r1.json" for tag in ("base", "coach"))}
    original = Path.open

    def checked(file, *args, **kwargs):
        assert file not in banned
        return original(file, *args, **kwargs)

    monkeypatch.setattr(Path, "open", checked)
    if variant == "same":
        assert feedback_pairs.analyze(path)["runs_per_arm"] == 1
    else:
        with pytest.raises(ValueError, match="mismatched settings"):
            feedback_pairs.analyze(path)


def test_sealed_key_detects_post_packet_plan_changes_even_when_job_digest_is_unchanged(shop):
    folder = publish(shop)
    key, _ = source.packets.build(shop)
    assert set(compare_grades.checked_batches(key)) == {"unit"}
    path = folder / ".batch/plan.json"
    config = read(path)
    config["plan"]["max_steps"] += 1
    source.packets.write(path, config)
    with pytest.raises(ValueError):
        compare_grades.checked_batches(key)


@pytest.mark.parametrize("field", ["answer_sha256", "dispatch"])
def test_bound_coverage_requires_the_dispatch_and_answer_hash_before_grading(shop, field):
    folder = publish(shop)
    row = read(folder / "runs.jsonl")
    del row[field]
    with pytest.raises(ValueError):
        grading.coverage_config(folder, [row])


@pytest.mark.parametrize("change", ["missing_ticket", "other_cluster", "other_repeat", "bad_hex", "wrong_type"])
def test_coverage_rejects_forged_or_reassigned_tickets(shop, change):
    folder = publish(shop, repeats=2)
    path = folder / ".batch/plan.json"
    config = read(path)
    rows = [json.loads(line) for line in (folder / "runs.jsonl").read_bytes().splitlines()]
    first, second = rows
    if change == "missing_ticket":
        first["dispatch"] = "b" * 32
    elif change == "other_cluster":
        first["cluster"] = "another-test-cluster"
    elif change == "other_repeat":
        first["dispatch"] = second["dispatch"]
    else:
        new = "A" * 32 if change == "bad_hex" else True
        config["tickets"][str(new)] = config["tickets"].pop(first["dispatch"])
        first["dispatch"] = new
        source.packets.write(path, config)
    with pytest.raises(ValueError):
        grading.coverage_config(folder, rows)


def test_coverage_does_not_treat_partly_bound_questions_as_one_v4_experiment(shop):
    folder = publish(shop)
    path = folder / ".batch/plan.json"
    config = read(path)
    config["plan"]["ids"].append("R")
    row = read(folder / "runs.jsonl")
    config["tickets"]["a" * 32] = ["R", 1, row["cluster"]]
    source.packets.write(path, config)
    peer = {**row, "scenario": "R", "dispatch": "a" * 32}
    del peer[RECEIPT]
    with pytest.raises(ValueError):
        grading.coverage_config(folder, [row, peer])


@pytest.mark.parametrize("field", ["plan_known", "answer_sha256", "index_sha256", "plan_sha256"])
def test_new_bound_key_cannot_drop_a_private_receipt_as_if_it_were_legacy(shop, field):
    publish(shop)
    key, _ = source.packets.build(shop)
    del key["Q-A"][field]
    with pytest.raises(ValueError):
        compare_grades.checked_batches(key)


def test_direct_answer_reader_requires_the_same_plan_and_question_used_for_the_standard(shop):
    folder = publish(shop)
    path = folder / "Q-r1.json"
    row = read(folder / "runs.jsonl")
    plan = read(folder / ".batch/plan.json")["plan"]
    keys = make_grading_packet.scenario_keys()
    context = {"row": row, "scenario": keys["Q"], "input_plan": plan}
    assert make_grading_packet._answer(path, **context) == ("private-response-1", row["answer_sha256"])
    for replacement in (
        {"scenario": keys["R"]},
        {"scenario": dict(keys["Q"], symptom="revision")},
        {"input_plan": None},
        {"input_plan": {}},
        {"row": dict(row, error="pilot_exit")},
    ):
        with pytest.raises(ValueError):
            make_grading_packet._answer(path, **(context | replacement))
