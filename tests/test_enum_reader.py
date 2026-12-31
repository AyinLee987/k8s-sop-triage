"""Synthetic R332 readback checks. No model output or answer labels are loaded."""

import json
from collections import Counter
from copy import deepcopy
from random import Random

import pytest

from scripts import enum_reader as r

SERVICES = ["abc", "abc-db", "hidden-option"]


def _raw():
    return {
        (k, a): {"evidence": "优先核查abc。", "dispatch": "hold", "service": "abc"}
        for k in r.TICKETS
        for a in r.ORIGINS
    }


def _play(task):
    records = {}
    for j, (repeat, *_) in task.jobs.items():
        values = dict.fromkeys(r.SLOTS, "abc" if repeat == 1 else "")
        records[j] = {
            "usage": [150, 35, 20],
            "issue": "",
            "marks": task.decode(j, values),
        }
    return {"jobs": task.jobs, "seal": task.seal(), "records": records}


def test_flat_deterministic_plans_and_repeat_seeds():
    raw = _raw()
    order = r.jobs(raw)
    assert order == r.jobs(dict(reversed(raw.items())))
    assert len(set(map(tuple, order.values()))) == 80
    assert list(order) == [f"{i:03}" for i in range(1, 81)]
    seen = Counter()
    for j, (repeat, origin, *tickets) in order.items():
        assert repeat == (1 if int(j) <= 40 else 2)
        assert len(set(tickets)) == len(tickets) == 9
        seen.update((repeat, origin, k) for k in tickets)
    assert seen == Counter((i, a, k) for i in (1, 2) for k, a in raw)
    for repeat, seed in ((1, 202612335), (2, 202612336)):
        keys = Random(seed).sample(r.TICKETS, 90)
        assert [repeat, "A1", *keys[:9]] in order.values()


def test_only_explanations_are_visible_and_out_of_pool_choice_is_hidden():
    raw = _raw()
    t = r.build(raw, SERVICES)
    assert t.model == "gpt-6.3-astra" and t.seal()["effort"] == "high"
    altered = {
        key: {
            **record,
            "service": "not-an-option",
            "dispatch": "send",
            "unused": "never show",
        }
        for key, record in raw.items()
    }
    other = r.build(altered, SERVICES)
    assert other.seal() == t.seal() and other.prompts == t.prompts
    assert t.schema["properties"] == {k: {"type": "string"} for k in r.SLOTS}
    for prompt in t.prompts.values():
        assert json.loads(prompt.splitlines()[-1]) == dict.fromkeys(
            r.SLOTS, "优先核查abc。"
        )
        for hidden in (
            "hidden-option",
            "q001",
            "B1",
            "A1",
            "hold",
            "dispatch",
            "service",
        ):
            assert hidden not in prompt
    values = dict.fromkeys(r.SLOTS, "abc")
    assert (
        t.decode("001", values) == other.decode("001", values) == {"votes": ["abc"] * 9}
    )


def test_blind_slots_are_bound_by_key_and_original_text():
    raw = _raw()
    _, origin, *keys = r.jobs(raw)["001"]
    notes = [
        None,
        "优先abc-db。",
        "首查abc-db。",
        "先查abc，xyz仅为占位。",
        "xyz是首选。",
        "先查ABC。",
        "abc与abc-db均可能。",
        "abc的耗时最高。",
        "如果问题复现，先看abc。",
    ]
    for k, note in zip(keys, notes, strict=True):
        raw[k, origin] = None if note is None else {"evidence": note, "service": "xyz"}
    t = r.build(raw, SERVICES)
    visible = json.loads(t.prompts["001"].splitlines()[-1])
    assert list(visible.values()) == ["", *notes[1:]]
    values = dict(
        zip(
            r.SLOTS, ["", "abc-db", "abc", "abc", "xyz", "abc", "", "", ""], strict=True
        )
    )
    expected = [None, "abc-db", None, "abc", None, None, "", "", ""]
    assert t.decode("001", dict(reversed(values.items()))) == {"votes": expected}
    values.update(k1="abc", k4=" abc", k7=True, k8="hidden-option")
    del values["k9"]
    assert t.decode("001", values) == {"votes": [None, "abc-db"] + [None] * 7}


def test_two_readings_failed_batch_missing_answer_and_missing_vote():
    raw = _raw()
    raw["q010", "B1"] = None
    t = r.build(raw, SERVICES)
    part = json.loads(json.dumps(_play(t)))
    _, origin, *keys = t.jobs["001"]
    part["records"]["001"] = {"issue": "exit", "usage": None, "marks": None}
    _, other, *names = t.jobs["041"]
    part["records"]["041"]["marks"]["votes"][3] = None
    result = r.votes(part, raw, SERVICES)
    assert len(result) == 360
    for key, record in raw.items():
        if record is None:
            assert result[key] == [None, None]
            continue
        a = None if key[0] in keys and key[1] == origin else "abc"
        b = None if key == (names[3], other) else ""
        assert result[key] == [a, b]
    assert "优先" not in json.dumps(part, ensure_ascii=False)


def test_exact_ticket_ids_and_origins():
    raw = _raw()
    item = raw.pop(("q001", "A1"))
    with pytest.raises(ValueError):
        r.jobs(raw)
    for key in (("q000", "A1"), ("q001", "other"), ("q091", "A1")):
        with pytest.raises(ValueError):
            r.jobs({**raw, key: item})


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: p["seal"].update(effort="low"),
        lambda p: p["seal"].update(sign="other"),
        lambda p: p["jobs"]["001"].__setitem__(0, True),
        lambda p: p["jobs"]["001"].reverse(),
        lambda p: p.update(jobs=dict(reversed(p["jobs"].items()))),
        lambda p: p.update(records=dict(reversed(p["records"].items()))),
        lambda p: p["records"].pop("080"),
        lambda p: p["records"]["003"].update(issue="exit"),
        lambda p: p["records"]["003"].update(usage=[150, 5, 151]),
        lambda p: p["records"]["003"]["marks"]["votes"].pop(),
        lambda p: p["records"]["003"]["marks"]["votes"].__setitem__(0, "hidden-option"),
        lambda p: p["records"]["003"]["marks"].update(evidence="text"),
    ],
)
def test_reject_broken_batch_bindings_and_invalid_projection(edit):
    raw = _raw()
    part = deepcopy(_play(r.build(raw, SERVICES)))
    edit(part)
    with pytest.raises(ValueError):
        r.votes(part, raw, SERVICES)


def test_seal_breaks_when_evidence_changes():
    raw = _raw()
    part = _play(r.build(raw, SERVICES))
    raw["q090", "B2"]["evidence"] += "补。"
    with pytest.raises(ValueError):
        r.votes(part, raw, SERVICES)
    raw["q090", "B2"]["evidence"] = " "
    with pytest.raises(ValueError):
        r.build(raw, SERVICES)
