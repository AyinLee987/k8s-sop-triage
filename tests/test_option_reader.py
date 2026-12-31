"""R330. All short answers and projected session results are synthetic."""

import json
from collections import Counter
from copy import deepcopy

import pytest

from scripts import option_reader as r

SERVICES = ["alpha", "beta", "beta-db", "gamma"]


def _answers():
    return {
        (f"ticket-{n:03}", origin): {
            "service": "alpha",
            "evidence": "beta不在可提交的选项中，只能填alpha。",
            "dispatch": "withheld",
            "truth": "hidden",
            "priority": n,
        }
        for n in range(90)
        for origin in r.ORIGINS
    }


def _page(task, j):
    return json.loads(task.prompts[j].splitlines()[-1])


def _play(task):
    rows = {}
    for j, (repeat, *_) in task.jobs.items():
        answer = dict.fromkeys(r.SLOTS, "beta" if repeat == 1 else "")
        rows[j] = {"usage": [100, 20, 40], "issue": "", "marks": task.decode(j, answer)}
    return {"jobs": task.jobs, "seal": task.seal(), "records": rows}


def test_fixed_source_batches_and_blind_schema():
    raw = _answers()
    t = r.build(raw, SERVICES)
    assert t.seal()["model"] == "gpt-6.3-astra" and t.seal()["effort"] == "high"
    assert len(t.jobs) == len(t.prompts) == 100
    assert list(t.jobs) == [f"{i:03}" for i in range(1, 101)]
    assert t.jobs == r.jobs(dict(reversed(raw.items())))
    assert r.build(dict(reversed(raw.items())), SERVICES).seal() == t.seal()
    assert len(set(map(tuple, t.jobs.values()))) == 100
    assert list(t.schema["properties"]) == list(r.SLOTS)
    assert all(x == {"type": "string"} for x in t.schema["properties"].values())
    batches = Counter()
    seen = {}
    for j, (repeat, origin, *ids) in t.jobs.items():
        assert repeat == (1 if int(j) <= 50 else 2)
        assert len(ids) == len(set(ids)) == 9
        seen.setdefault((repeat, origin), []).extend(ids)
        batches[repeat, origin] += 1
        assert list(_page(t, j)) == list(r.SLOTS)
        assert all(set(o) == {"service", "evidence"} for o in _page(t, j).values())
        for forbidden in (
            "ticket-",
            "withheld",
            "hidden",
            "gamma",
            "priority",
            "truth",
            "dispatch",
            "extra",
        ):
            assert forbidden not in t.prompts[j]
    assert len(batches) == 10 and set(batches.values()) == {10}
    for origin in r.ORIGINS:
        keys = sorted(k for k, o in raw if o == origin)
        assert sorted(seen[1, origin]) == sorted(seen[2, origin]) == keys
        assert seen[1, origin] != seen[2, origin]


def test_invalid_read_is_local_to_one_slot_and_only_exact_candidates_survive():
    raw = _answers()
    _, source, *ids = r.jobs(raw)["001"]
    raw[ids[0], source] = None
    raw[ids[1], source]["evidence"] = "beta-db不在选项"
    raw[ids[2], source]["evidence"] = "betax不在选项"
    raw[ids[3], source]["evidence"] = "omega不在选项"
    raw[ids[8], source]["evidence"] = "有beta的指标，没有其他服务的追踪。"
    task = r.build(raw, SERVICES)
    assert _page(task, "001")["k1"] == {"service": "", "evidence": ""}
    answer = {
        "k9": "",
        "k8": "beta",
        "k7": True,
        "k6": "gamma",
        "k5": "alpha",
        "k4": "omega",
        "k3": "beta",
        "k2": "beta",
        "k1": "",
    }
    expect = [None] * 7 + ["beta", ""]
    assert task.decode("001", answer) == {"votes": expect}
    del answer["k8"]
    assert task.decode("001", answer)["votes"] == [None] * 8 + [""]
    answer.update(k2="beta-db", k3=" beta", k8="Beta")
    assert task.decode("001", answer)["votes"] == [None, "beta-db"] + [None] * 6 + [""]


def test_full_projected_roundtrip_missing_record_failure_and_no_claim_are_distinct():
    raw = _answers()
    raw["ticket-000", "S"] = None
    t = r.build(raw, SERVICES)
    part = json.loads(json.dumps(_play(t)))
    _, origin, *keys = t.jobs["001"]
    part["records"]["001"] = {"usage": None, "issue": "exit", "marks": None}
    decoded = r.votes(part, raw, SERVICES)
    assert decoded.keys() == raw.keys()
    for key, value in decoded.items():
        if raw[key] is None:
            assert value == [None, None]
        elif key[1] == origin and key[0] in keys:
            assert value == [None, ""]
        else:
            assert value == ["beta", ""]
    assert "evidence" not in json.dumps(part)
    assert "不在" not in json.dumps(part, ensure_ascii=False)


def test_shape_and_sources_are_fixed():
    raw = _answers()
    for wrong in ([], ["alpha", "alpha"], ["beta"], ["alpha", ""]):
        with pytest.raises(ValueError):
            r.build(raw, wrong)
    item = raw.pop(("ticket-000", "E"))
    with pytest.raises(ValueError):
        r.jobs(raw)
    raw["other", "E"] = item
    with pytest.raises(ValueError):
        r.jobs(raw)
    raw["ticket-000", "E"] = raw.pop(("other", "E"))
    item["evidence"] = "  "
    with pytest.raises(ValueError):
        r.build(raw, SERVICES)


@pytest.fixture(scope="module")
def frozen():
    raw = _answers()
    return raw, _play(r.build(raw, SERVICES))


@pytest.mark.parametrize(
    "edit",
    [
        lambda d: d["seal"].update(sign="x"),
        lambda d: d["seal"].update(effort="low"),
        lambda d: d["jobs"]["001"].__setitem__(0, True),
        lambda d: d["jobs"]["001"].reverse(),
        lambda d: d.update(jobs=dict(reversed(d["jobs"].items()))),
        lambda d: d.update(records=dict(reversed(d["records"].items()))),
        lambda d: d["records"].pop("100"),
        lambda d: d["records"]["001"].update(issue="exit"),
        lambda d: d["records"]["001"].update(usage=[100, 10, 101]),
        lambda d: d["records"]["001"].update(usage=[True, 0, 0]),
        lambda d: d["records"]["001"]["marks"]["votes"].pop(),
        lambda d: d["records"]["001"]["marks"].update(evidence="prose"),
        lambda d: d["records"]["001"]["marks"]["votes"].__setitem__(0, "gamma"),
        lambda d: d["records"]["001"]["marks"]["votes"].__setitem__(0, "alpha"),
    ],
)
def test_reject_invalid_seals_positions_and_vote_projections(frozen, edit):
    raw, part = frozen
    bad = deepcopy(part)
    edit(bad)
    with pytest.raises(ValueError):
        r.votes(bad, raw, SERVICES)


def test_changed_source_text_breaks_the_seal(frozen):
    raw, part = frozen
    revised = deepcopy(raw)
    revised["ticket-000", "E"]["evidence"] += "补充。"
    with pytest.raises(ValueError):
        r.votes(part, revised, SERVICES)
