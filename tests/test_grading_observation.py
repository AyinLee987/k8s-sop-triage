"""Synthetic V4 pilot observations sealed before publication and verified without reopening answers."""

import re
from copy import deepcopy
from pathlib import Path

import pytest
import test_feedback_pair_inputs as source
from test_feedback_grading_groups import _grade
from test_grading_usage_binding import read
from test_observation_integrity import completed, observe
from test_route_snapshot import done, poll

from scripts import compare_grades, holmes_pilot, make_grading_packet
from triage import remediate, route_prompt, route_snapshot, traffic_scope
from triage.grading import digest, packet_id

lab, packet_lab = source.lab, source.packet_lab
FIELD = "observation_sha256"


def publish(root, tag="base", mode=source.NONE, *, row=None, plan=None, adjust=None, route=None, **options):
    """Let the real journal hash both views after any intentional discrepancy has been introduced."""
    write = source.packets.write
    settings = dict(plan or {})
    counts = None
    if route:
        revision, available = route
        settings.setdefault("route_count_mode", revision)
        sample = poll(done(1), done(2, "POST /cart/checkout", 12), done(3, "POST /cart/checkout", 13))
        snapshot = route_snapshot.capture(*sample)
        if revision == route_prompt.COMPACT_MODE:
            snapshot = route_prompt.compact(sample[0], snapshot)
        assert snapshot is not None

    def index(item):
        nonlocal counts
        if route:
            include = available(item) if callable(available) else available
            counts = snapshot if include else None
            item.update(before=deepcopy(sample[0]), route_count_mode=revision, route_counts_available=include)
        if callable(row):
            row(item)
        else:
            item.update(row or {})

    def archive(path, data):
        assert path.parent.parent.name == "attempts"
        raw = deepcopy(data)
        prompt = holmes_pilot.build_prompt({"symptom": "sample"}, "boutique", raw["frame"], raw["before"], "v4")
        if route:
            raw.update(route_count_mode=revision, route_counts=counts)
            prompt += "\n\n" + route_prompt.section(raw["before"], counts, mode=revision)
        raw["prompt"] = prompt
        history = raw["messages"]
        user = next((m for m in history if m["role"] == "user"), None)
        if user is None:
            user = {"role": "user"}
            history.insert(0, user)
        user["content"] = prompt + "\n\nSynthetic tool instructions"
        if adjust:
            adjust(raw)
        write(path, raw)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(source.packets, "write", archive)
        return source.publish(root, tag, mode, plan=settings, row=index, **options)


def build(root, tags="base", *, bind=True, usage=False, out="blind"):
    args = ["--tags", tags, "--out", out]
    if bind:
        args.append("--bind-observation")
    if usage:
        args.append("--bind-usage")
    make_grading_packet.main(args)
    return read(root / out / "blind_key.json")


def reject(root):
    with pytest.raises(SystemExit) as stop:
        build(root)
    assert stop.value.code == 2 and not (root / "blind").exists()


@pytest.mark.parametrize("usage", [False, True])
def test_joint_key_is_private_and_rechecks_without_answers(lab, monkeypatch, usage):
    publish(lab, repeats=2, prior={1: [7]})
    publish(lab, "coach", source.V2, repeats=2, expose=True)
    control = build(lab, "coach,base", bind=False, usage=usage, out="control")
    key = build(lab, "coach,base", usage=usage)
    assert len(key) == 4
    assert packet_id(key) != packet_id(control)
    prompt = (lab / "blind/gemini_prompt.md").read_text(encoding="utf8")
    baseline = (lab / "control/gemini_prompt.md").read_text(encoding="utf8")
    assert prompt.replace(packet_id(key), "<id>") == baseline.replace(packet_id(control), "<id>")
    assert FIELD not in prompt and "Synthetic tool instructions" not in prompt
    for code, link in key.items():
        assert FIELD not in control[code] and link.keys() == control[code].keys() | {FIELD}
        assert re.fullmatch("[a-f0-9]{64}", link[FIELD]) and link[FIELD] not in prompt
        assert ("usage_sha256" in link) is usage
    path = _grade(lab, key)
    banned = {lab / link["answer_file"] for link in key.values()}
    original = Path.open

    def check_open(self, *args, **kwargs):
        assert self not in banned
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", check_open)
    _, checked = compare_grades.load(path)
    batches = compare_grades.checked_batches(checked)
    assert set(batches) == {"base", "coach"}
    assert (batches["base"].attempts is not None) is usage


@pytest.mark.parametrize("state", ["empty", "unavailable", "invalid", "inconsistent", "delayed"])
def test_distinct_legitimate_monitor_states_can_be_bound(lab, state):
    obs = observe(home=0)
    settings = {}
    if state == "unavailable":
        obs.update(observation_error="frontend_logs_unavailable")
    elif state == "invalid":
        obs = observe(completed("same"), completed("same", status=500))
        assert obs["requests"] and obs["observation_error"] == "invalid_request_complete"
    elif state == "inconsistent":
        obs = observe()
        obs.update(observation_error="inconsistent_frontend_window", resolved=False)
    elif state == "delayed":
        settings["investigate_after_s"] = {"Q": 60}
        obs = observe(completed("single"))
        obs.update(seconds_basis=traffic_scope.SINCE, seconds=165)

    def block(raw):
        history = raw["conversation_history"] = raw.pop("messages")
        history[0]["content"] = [{"type": "text", "text": history[0]["content"]}]
        history.insert(0, {"role": "system", "content": "synthetic"})

    publish(lab, row={"before": obs}, plan=settings, adjust=block)
    key = build(lab)
    assert FIELD in key["Q-A"]
    assert compare_grades.checked_batches(key)["base"].rows["Q-A"]["before"] == obs


@pytest.mark.parametrize("mode", [route_prompt.MODE, route_prompt.COMPACT_MODE])
@pytest.mark.parametrize("available", [True, False])
def test_route_receipt_distinguishes_missing_from_a_measured_zero(lab, mode, available):
    publish(lab, route=(mode, available))
    key = build(lab)
    row = compare_grades.checked_batches(key)["base"].rows["Q-A"]
    assert row["route_counts_available"] is available and row["route_count_mode"] == mode
    assert key["Q-A"][FIELD] == digest(
        {
            "version": 1,
            "answer_sha256": row["answer_sha256"],
            "before": row["before"],
            "route_count_mode": mode,
            "route_counts_available": available,
        }
    )


def test_bad_second_repeat_rejects_even_with_an_earlier_valid_count(lab):
    def mismatch(row):
        if row["repeat"] == 2:
            row["route_counts_available"] = True

    publish(lab, repeats=2, route=(route_prompt.MODE, lambda row: row["repeat"] == 1), row=mismatch)
    reject(lab)


@pytest.mark.parametrize(
    "change",
    [
        lambda a: a.update(frame="none"),
        lambda a: a.update(metrics=0),
        lambda a: a.update(prompt_version="v3"),
        lambda a: a["before"].update(excluded_health_lines=1),
        lambda a: a.pop("prompt"),
        lambda a: a.pop("messages"),
        lambda a: a["messages"].pop(0),
        lambda a: a["messages"][0].update(content=a["prompt"] + " changed on the same line"),
        lambda a: a["messages"][0].update(content=a["prompt"].replace("sample", "different")),
        lambda a: a["messages"].insert(0, {"role": "user", "content": "different initial complaint"}),
    ],
    ids=[
        "frame",
        "metrics",
        "version",
        "hidden_counter",
        "prompt",
        "history",
        "user",
        "suffix",
        "symptom",
        "first",
    ],
)
def test_only_the_opt_in_requires_matching_raw_inputs(lab, change):
    publish(lab, adjust=change)
    assert FIELD not in build(lab, bind=False, out="control")["Q-A"]
    reject(lab)


def test_matching_prompt_and_user_message_still_need_the_actual_summary(lab):
    def wrong(raw):
        summary = remediate.describe(raw["before"], checkout=True)
        replacement = remediate.describe(observe(home=0), checkout=True)
        raw["prompt"] = raw["prompt"].replace(summary, replacement)
        raw["messages"][0]["content"] = raw["prompt"]
        assert replacement in raw["prompt"]

    publish(lab, adjust=wrong)
    reject(lab)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"omit": ("observation_revision",)},
        {"omit": ("investigate_after_s",)},
        {"plan": {"investigate_after_s": {"Q": 60}}},
        {"plan": {"prompt": "v3"}},
        {"plan": {"metrics": True}},
        {"plan": {"frame": "none"}},
        {"row": {"route_counts_available": False}},
        {"row": {"route_counts_available": False}, "route": (route_prompt.MODE, True)},
        {"row": {"route_counts_available": True}, "route": (route_prompt.MODE, False)},
        {"plan": {"route_count_mode": route_prompt.COMPACT_MODE}, "route": (route_prompt.MODE, True)},
        {"route": (route_prompt.MODE, True), "adjust": lambda a: a.update(route_counts=None)},
        {
            "route": (route_prompt.COMPACT_MODE, True),
            "adjust": lambda a: a["route_counts"].update(slow_orders=1),
        },
    ],
)
def test_unregistered_or_inconsistent_options_reject_the_whole_packet(lab, kwargs):
    publish(lab, **kwargs)
    reject(lab)


def test_historical_answers_remain_gradeable_without_the_new_binding(lab):
    source.packets.sample(lab, "base")
    assert FIELD not in build(lab, bind=False, out="control")["Q-A"]
    reject(lab)


@pytest.mark.parametrize("change", ["missing", "mismatch", "index"])
def test_resealed_packet_still_checks_the_observation_against_the_index(lab, change):
    folder = publish(lab)
    publish(lab, "coach", source.V2)
    key = build(lab, "coach,base")
    link = next(item for item in key.values() if item["tag"] == "base")
    if change == "missing":
        del link[FIELD]
    elif change == "mismatch":
        link[FIELD] = "0" * 64
    else:
        index = folder / "runs.jsonl"
        row = read(index)
        row["before"] = observe(home=0)
        source.packets.write(index, row)
        link["index_sha256"] = digest(row)
    seal = packet_id(key)
    for item in key.values():
        item["packet_id"] = seal
    source.packets.write(lab / "blind/blind_key.json", key)
    path = _grade(lab, key)
    with pytest.raises(ValueError):
        _, checked = compare_grades.load(path)
        compare_grades.checked_batches(checked)
