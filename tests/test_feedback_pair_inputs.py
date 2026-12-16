"""Two synthetic journals, one blind packet. Never consult a live model, cluster or result tree."""

import json
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest
import test_make_grading_packet as packets
from test_coach_experiment import tagged
from test_coach_experiment_v2 import tagged_v2
from test_feedback_grading_groups import _grade
from test_observation_integrity import completed, observe

from scripts import compare_grades
from scripts import feedback_pairs as pairs
from triage import coach_feedback, grading_feedback, log_precision, traffic_scope
from triage.batch_journal import Journal
from triage.grading import packet_id

NONE, V1, V2 = grading_feedback.NONE, coach_feedback.MODE, coach_feedback.ARGUMENT_MODE
packet_lab = packets.lab


@pytest.fixture
def lab(packet_lab, monkeypatch):
    monkeypatch.setattr(compare_grades, "REPO", packet_lab)
    path = packet_lab / "scenarios/boutique_v4.yaml"
    (question,) = json.loads(path.read_bytes())
    question.update(app="boutique", bank=4, pool="learn", split="dev")
    packets.write(path, [question, dict(question, id="R")])
    return packet_lab


def publish(root, tag, mode, *, repeats=1, plan=None, row=None, omit=(), expose=False, sid="Q", prior=None):
    """Seal even inconsistent inputs through real reservations, publications and receipts."""
    folder = root / "results/holmes_batch" / tag
    settings = {
        "ids": [sid],
        "shards": 1,
        "frame": "prod",
        "metrics": False,
        "skills": "",
        "prompt": "auto",
        "max_steps": 25,
        "noise": "none",
        "log_window_mode": "upstream",
        "model_sha256": sha256(b"private-model").hexdigest(),
        "skill_sha256": sha256(b"").hexdigest(),
        **traffic_scope.revisions(),
        "investigate_after_s": {sid: 0.0},
        **(plan or {}),
    }
    if mode != NONE:
        settings["coach_feedback_mode"] = mode
    for name in omit:
        settings.pop(name)
    jobs = {(sid, i) for i in range(1, repeats + 1)}
    prior = prior or {}
    journal = Journal(folder)
    with journal.exclusive(1):
        limit = repeats + sum(map(len, prior.values()))
        journal.configure(settings, [], limit, planned_repeats=repeats)
        rows = []
        for job in sorted(jobs):
            rep = job[1]
            name = f"{sid}-r{rep}.json"
            info = {
                "frame": "prod",
                "metrics": False,
                "prompt_version": "v4",
                "noise": [],
                "before": observe(completed("order-1"), completed("order-2")),
            }
            if settings.get("log_window_mode") == log_precision.MODE:
                info["log_window_mode"] = log_precision.MODE
            text = f"private-response-{rep}"
            if expose and mode != NONE:
                answer = tagged_v2() if mode == V2 else tagged()
            else:
                answer = {
                    "result": text,
                    "messages": [{"role": "assistant", "content": text}],
                    "num_llm_calls": 1,
                    "tool_calls": [],
                }
            if mode != NONE:
                answer["coach_feedback_mode"] = mode
            answer.update(info, total_tokens=220)
            item = dict(
                scenario=sid,
                repeat=rep,
                cluster="private-cluster",
                exit=0,
                answer_file=(folder / name).relative_to(root).as_posix(),
                tool_calls=len(answer["tool_calls"]),
                total_tokens=220,
                **info,
                **grading_feedback.verified_assignment(answer),
            )
            if callable(row):
                row(item)
            else:
                item.update(row or {})
            for field in info:
                if field in item:
                    answer[field] = item[field]
                else:
                    answer.pop(field, None)
            for n, amount in enumerate(prior.get(rep, ())):
                ticket = journal.reserve(job, item["cluster"], retry=n > 0)
                if amount != "interrupted":
                    failure = {
                        "scenario": sid,
                        "repeat": rep,
                        "exit": 1,
                        "error": "pilot_exit",
                        "total_tokens": amount,
                    }
                    journal.finish(ticket, failure)
            item["dispatch"] = ticket = journal.reserve(job, item["cluster"], retry=bool(prior.get(rep)))
            attempt = journal.directory / "attempts" / ticket / name
            packets.write(attempt, answer)
            item["answer_sha256"] = sha256(attempt.read_bytes()).hexdigest()
            journal.stage(1, item, attempt)
            rows = journal.publish(1, jobs, rows, folder / "runs.jsonl")
    return folder


def packet(root, *tags):
    key, _ = packets.build(root, ",".join(tags))
    return Path(_grade(root, key))


@pytest.mark.parametrize(("left", "right"), [(NONE, V1), (NONE, V2), (V1, V2)])
def test_joint_packet_orders_modes_even_with_zero_exposure(lab, left, right, capsys):
    for tag, mode in (("private-z", left), ("private-a", right)):
        publish(lab, tag, mode, repeats=2)
    path = packet(lab, "private-a", "private-z")
    result = pairs.analyze(path)
    assert (result["left"], result["right"], result["runs_per_arm"]) == (left, right, 2)
    capsys.readouterr()
    pairs.main([str(path)])
    out = capsys.readouterr()
    assert json.loads(out.out) == result
    assert "private-" not in out.out + out.err


@pytest.mark.parametrize(("noise", "ids"), [("random", ["x"]), ("x,y", ["x", "y"])])
def test_actual_hint_receipts_with_matching_noise_and_window(lab, noise, ids):
    for tag, mode in (("one", V1), ("two", V2)):
        before = observe(completed("order-1"), completed("order-2"), home=40 if mode == V1 else 60)
        publish(
            lab,
            tag,
            mode,
            plan={"noise": noise, "prompt": "v4", "log_window_mode": log_precision.MODE},
            row={"noise": ids, "before": before},
            expose=True,
        )
    assert pairs.analyze(packet(lab, "one", "two"))["runs_per_arm"] == 1


@pytest.mark.parametrize("modes", [(V1,), (NONE, NONE), (V2, V2), (V1, V1, V2), (NONE, V1, V2)])
def test_requires_one_tag_per_distinct_mode(lab, modes):
    tags = [f"tag-{i}" for i in range(len(modes))]
    for tag, mode in zip(tags, modes, strict=True):
        publish(lab, tag, mode)
    path = packet(lab, *tags)
    with pytest.raises(ValueError):
        pairs.analyze(path)


@pytest.mark.parametrize(
    "change",
    [
        {"sid": "R"},
        {"repeats": 2},
        {"plan": {"prompt": "v4"}},
        {"plan": {"max_steps": 24}},
        {"plan": {"model_sha256": "b" * 64}},
        {"plan": {"skill_sha256": "d" * 64}},
        {"plan": {"skills": "private-skills"}},
        {"plan": {"extra_setting": True}},
    ],
)
def test_different_jobs_or_settings_cannot_use_the_intersection(lab, change):
    publish(lab, "one", NONE)
    publish(lab, "two", V2, **change)
    path = packet(lab, "one", "two")
    with pytest.raises(ValueError):
        pairs.analyze(path)


@pytest.mark.parametrize(
    "bad",
    [
        {"omit": ("observation_revision",)},
        {"omit": ("investigate_after_s",)},
        {"omit": ("skills",)},
        {"omit": ("model_sha256",)},
        {"omit": ("skill_sha256",)},
        {"omit": ("max_steps",)},
        {"plan": {"investigate_after_s": {"Q": False}}},
        {"plan": {"investigate_after_s": {"Q": 1.0}}},
        {"plan": {"model_sha256": "A" * 64}},
        {"plan": {"skill_sha256": "a" * 63}},
        {"plan": {"max_steps": True}},
        {"plan": {"max_steps": 0}},
        {"plan": {"max_steps": 25.0}},
        {"row": {"cluster": ""}},
        {"row": {"noise": "none"}},
        {"row": {"noise": ["x"]}},
        {"plan": {"noise": "x,y"}, "row": {"noise": ["y", "x"]}},
        {"row": {"metrics": 0}},
        {"row": {"frame": "none"}},
        {"row": {"log_window_mode": "upstream"}},
        {"row": lambda r: r.pop("before")},
        {"row": lambda r: r["before"].update(requests=0)},
        {"plan": {"log_window_mode": log_precision.MODE}, "row": lambda r: r.pop("log_window_mode")},
    ],
)
def test_matching_defects_do_not_make_a_valid_pair(lab, bad):
    publish(lab, "one", NONE, **bad)
    publish(lab, "two", V2, **bad)
    path = packet(lab, "one", "two")
    with pytest.raises(ValueError):
        pairs.analyze(path)


@pytest.mark.parametrize("field", ["noise", "cluster"])
def test_check_each_repeat_even_if_aggregate_values_are_the_same(lab, field):
    def swap(item):
        n = item["repeat"]
        if item.get("coach_feedback_mode"):
            n = 3 - n
        item[field] = [f"noise-{n}"] if field == "noise" else f"node-{n}"

    for tag, mode in (("one", NONE), ("two", V1)):
        publish(lab, tag, mode, repeats=2, plan={"noise": "random" if field == "noise" else "none"}, row=swap)
    path = packet(lab, "one", "two")
    with pytest.raises(ValueError):
        pairs.analyze(path)


def test_plain_arm_must_also_use_v4_and_cli_discloses_no_source(lab, capsys):
    publish(lab, "private-old", NONE, row={"prompt_version": "v3"})
    publish(lab, "private-new", V2)
    path = packet(lab, "private-old", "private-new")
    with pytest.raises(ValueError):
        pairs.analyze(path)
    capsys.readouterr()
    with pytest.raises(SystemExit) as stop:
        pairs.main([str(path)])
    out = capsys.readouterr()
    assert stop.value.code == 2 and not out.out and "private-" not in out.err


def test_unknown_ordinary_repeat_target_is_not_a_paired_control(lab):
    manifest = publish(lab, "legacy", NONE) / ".batch/plan.json"
    config = json.loads(manifest.read_bytes())
    del config["planned_repeats"]
    packets.write(manifest, config)
    publish(lab, "new", V2)
    path = packet(lab, "legacy", "new")
    with pytest.raises(ValueError):
        pairs.analyze(path)


@pytest.mark.parametrize("defect", ["old-unbound-plan", "different-reference"])
def test_gradeable_receipts_can_still_be_unfit_for_pairing(lab, defect):
    publish(lab, "one", NONE)
    publish(lab, "two", V2)
    key, _ = packets.build(lab, "one,two")
    if defect == "old-unbound-plan":
        for item in key.values():
            del item["plan_sha256"]
    else:
        key["Q-A"]["reference_sha256"] = "a" * 64
    for item in key.values():
        item["packet_id"] = packet_id(key)
    packets.write(lab / "blind/blind_key.json", key)
    path = Path(_grade(lab, key))
    _, validated = compare_grades.load(path)
    assert len(compare_grades.tokens(validated)) == 2
    with pytest.raises(ValueError):
        pairs.analyze(path)


def test_reused_dispatch_identity_across_otherwise_valid_journals(lab, monkeypatch):
    monkeypatch.setattr("triage.batch_journal.uuid4", lambda: UUID(int=1, version=4))
    publish(lab, "one", NONE)
    publish(lab, "two", V2)
    path = packet(lab, "one", "two")
    with pytest.raises(ValueError):
        pairs.analyze(path)


def test_even_identical_post_grading_edits_in_both_plans_are_detected(lab):
    folders = [publish(lab, "one", V1), publish(lab, "two", V2)]
    path = packet(lab, "one", "two")
    for folder in folders:
        manifest = folder / ".batch/plan.json"
        config = json.loads(manifest.read_bytes())
        config["plan"]["max_steps"] += 1
        packets.write(manifest, config)
    with pytest.raises(ValueError):
        pairs.analyze(path)


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("failure", ["empty", "unavailable", "invalid", "inconsistent"])
def test_unusable_frontend_poll_can_never_have_measured_route_counts(lab, available, failure):
    from triage import route_prompt

    stats = observe(home=0)
    if failure == "unavailable":
        stats.update(observation_error="frontend_logs_unavailable")
    elif failure == "invalid":
        stats = observe(completed("one"), completed("one", status=500))
    elif failure == "inconsistent":
        stats = observe()
        stats.update(observation_error="inconsistent_frontend_window", resolved=False)
    plan = {"route_count_mode": route_prompt.MODE}
    for tag, mode in (("one", NONE), ("two", V2)):
        row = {**plan, "before": stats, "route_counts_available": available and mode == V2}
        publish(lab, tag, mode, plan=plan, row=row)
    path = packet(lab, "one", "two")
    if available:
        with pytest.raises(ValueError, match="inconsistent route count availability"):
            pairs.analyze(path)
    else:
        assert pairs.analyze(path)["runs_per_arm"] == 1
