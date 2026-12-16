"""Bind blind grades to synthetic experiment plans without disclosing assignments."""

import json

import pytest
import test_make_grading_packet as packets
from test_feedback_grading_packet import published
from test_grading_contract import judge, refused

from scripts import compare_grades as compare
from triage.batch_journal import Journal
from triage.grading import check_packet, digest, packet_id

lab = packets.lab
FIELD = "plan_sha256"
SETTINGS = {"model_sha256": "a" * 64, "skill_sha256": "b" * 64, "noise": "private-noise"}


def _read(path):
    return json.loads(path.read_bytes())


def _configure(plan, row, answer):
    plan.update(SETTINGS)


@pytest.fixture
def cohort(lab, monkeypatch):
    monkeypatch.setattr(compare, "REPO", lab)
    packets.sample(lab)
    first = published(lab, "private-first", mutate=_configure)
    second = published(lab, "private-second", mutate=_configure)
    path = second / ".batch/plan.json"
    packets.write(path, _read(path) | {"max_starts": 43})
    key, prompt = packets.build(lab, "unit,private-first,private-second")
    return lab, first, key, prompt


def _reseal(key):
    receipt = packet_id(key)
    for link in key.values():
        link["packet_id"] = receipt
    return {"packet_id": receipt}


def test_only_registered_plans_are_bound_independently_of_tags_tickets_and_budget(cohort):
    lab, first, key, prompt = cohort
    plan = _read(first / ".batch/plan.json")["plan"]
    expected = digest({"plan": plan, "planned_repeats": 1})
    assert len(key) == 3
    for link in key.values():
        if link["tag"] == "unit":
            assert not link["plan_known"] and FIELD not in link
        else:
            assert link["plan_known"] and link[FIELD] == expected
    for private in (FIELD, expected, "private-first", "private-second", *SETTINGS.values()):
        assert private not in prompt
    grade = judge(lab, key, prompt)
    assert compare.load(grade)[1] == key
    assert compare.tokens(key) == {code: 220 if row["plan_known"] else None for code, row in key.items()}


def test_every_repeat_uses_the_registered_target_and_budget_changes_do_not_invalidate_grades(
    lab, monkeypatch
):
    monkeypatch.setattr(compare, "REPO", lab)
    folder = published(lab, mutate=_configure)
    journal = Journal(folder)
    plan = _read(journal.manifest)["plan"]
    index = folder / "runs.jsonl"
    first = _read(index)
    with journal.exclusive(1):
        journal.configure(plan, [first], 2, planned_repeats=2)
        ticket = journal.reserve(("Q", 2), "local", False)
        row = dict(first, repeat=2, dispatch=ticket, answer_file=first["answer_file"].replace("r1.", "r2."))
        attempt = journal.directory / "attempts" / ticket / "Q-r2.json"
        packets.write(attempt, _read(folder / "Q-r1.json"))
        journal.stage(1, row, attempt)
        rows = journal.publish(1, {("Q", 2)}, [first], index)
    key, _ = packets.build(lab, "cart")
    assert {link[FIELD] for link in key.values()} == {digest({"plan": plan, "planned_repeats": 2})}
    with journal.exclusive(1):
        journal.configure(plan, rows, 5, planned_repeats=2)
    assert compare.tokens(key) == {"Q-A": 220, "Q-B": 220}
    rebuilt, _ = packets.build(lab, "cart", out="expanded")
    assert rebuilt == key
    for code in key:
        # A valid-looking digest on one repeat may come from a different plan.
        wrong = {k: dict(v) for k, v in key.items()}
        wrong[code][FIELD] = digest({"plan": plan, "planned_repeats": 1})
        _reseal(wrong)
        with pytest.raises(ValueError):
            compare.tokens(wrong)


@pytest.mark.parametrize("field", ["model_sha256", "skill_sha256", "noise", "prompt"])
def test_changed_experiment_rejects_old_grades_despite_unchanged_coverage_and_index(cohort, capsys, field):
    lab, folder, key, prompt = cohort
    path = judge(lab, key, prompt)
    manifest = folder / ".batch/plan.json"
    config = _read(manifest)
    config["plan"][field] = {"noise": "none", "prompt": "v4"}.get(field, "c" * 64)
    packets.write(manifest, config)
    with pytest.raises(ValueError):
        compare.tokens(key)
    refused(path, capsys)
    updated, _ = packets.build(lab, "unit,private-first,private-second", out="new")
    assert packet_id(updated) != packet_id(key)
    assert {k: v["index_sha256"] for k, v in key.items()} == {
        k: v["index_sha256"] for k, v in updated.items()
    }


def test_model_change_during_answer_read_stops_publication_even_when_the_answer_is_unchanged(
    lab, monkeypatch
):
    folder = published(lab, mutate=_configure)
    manifest, answer = folder / ".batch/plan.json", folder / "Q-r1.json"
    original = answer.read_bytes()
    regular = packets.packet._regular

    def replace_plan(path):
        payload = regular(path)
        if path == answer:
            # Coverage was checked against the old plan. The journal will see the new one.
            config = _read(manifest)
            config["plan"]["model_sha256"] = "d" * 64
            packets.write(manifest, config)
        return payload

    with monkeypatch.context() as patch:
        patch.setattr(packets.packet, "_regular", replace_plan)
        packets.rejected(lab, "cart")
    config = _read(manifest)
    assert config["plan"]["model_sha256"] == "d" * 64 and answer.read_bytes() == original
    key, _ = packets.build(lab, "cart")
    assert key["Q-A"][FIELD] == digest({"plan": config["plan"], "planned_repeats": 1})


def test_an_old_packet_without_any_plan_digests_can_still_be_loaded_and_accounted_for(cohort):
    lab, _, key, prompt = cohort
    path = judge(lab, key, prompt)
    for link in key.values():
        link.pop(FIELD, None)
    packets.write(path, _read(path) | _reseal(key))
    packets.write(path.with_name("blind_key.json"), key)
    _, loaded = compare.load(path)
    assert loaded == key and list(compare.tokens(loaded).values()).count(220) == 2


def test_plan_digest_alone_cannot_bypass_validation_as_an_unsealed_legacy_key():
    with pytest.raises(ValueError):
        check_packet([], {"Q-A": {FIELD: "a" * 64}})


@pytest.mark.parametrize(
    "defect",
    ["missing", "unknown", None, False, "A" * 64, "a" * 63, "a" * 65, "x" * 64, "a" * 64 + "\n", ["a" * 64]],
)
def test_new_packet_requires_complete_lowercase_digests_only_for_known_plans(cohort, defect):
    _, _, key, _ = cohort
    known = next(link for link in key.values() if link["plan_known"])
    if defect == "missing":
        del known[FIELD]
    elif defect == "unknown":
        unknown = next(link for link in key.values() if not link["plan_known"])
        unknown[FIELD] = known[FIELD]
    else:
        known[FIELD] = defect
    # Matching packet ids isolate the structural checks from the ordinary receipt check.
    with pytest.raises(ValueError):
        check_packet(_reseal(key), key)
