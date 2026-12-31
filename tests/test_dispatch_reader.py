"""R333. Synthetic-only checks of paired scheduling, blinding and slot projections."""

import json
from collections import Counter
from random import Random

import pytest

from scripts import dispatch_reader as r

SERVICES = ["alpha", "beta", "beta-db", "hidden-service"]
NOTE = "先查alpha，缺请求计时；也可核查beta。缺请求计时。"


def _answers():
    return {
        (k, origin): {
            "service": "alpha",
            "evidence": NOTE,
            "dispatch": "hidden-decision",
            "truth": "unseen",
        }
        for k in r.TICKETS
        for origin in r.ORIGINS
    }


def test_repetition_seeds_consecutive_pairs_and_exact_coverage():
    raw = _answers()
    jobs = r.jobs(raw)
    assert jobs == r.jobs(dict(reversed(raw.items())))
    assert list(jobs) == [f"{i:03}" for i in range(1, 201)]
    values = list(jobs.values())
    assert len({tuple(v) for v in values}) == 200
    seen = Counter()
    order = Counter()
    for i in range(0, 200, 2):
        left, right = values[i : i + 2]
        repeat, arm, origin, *tickets = left
        assert repeat == (1 if i < 100 else 2)
        assert len(tickets) == len(set(tickets)) == 9
        assert right == [repeat, "B" if arm == "A" else "A", origin, *tickets]
        seen.update((repeat, origin, k) for k in tickets)
        order[repeat, origin, arm] += 1
    assert seen == Counter((n, origin, k) for n in (1, 2) for k, origin in raw)
    assert len(order) == 20 and set(order.values()) == {5}
    for repeat in (1, 2):
        head = Random(202612333 + repeat).sample(r.TICKETS, 90)[:9]
        assert [repeat, "A", "first", *head] in values


def test_no_side_channel_in_paired_prompts_or_schema():
    raw = _answers()
    stage = r.build(raw, SERVICES)
    assert stage.model == "gpt-6.3-astra" and stage.seal()["effort"] == "high"
    assert list(stage.schema["properties"]) == list(r.SLOTS)
    assert "enum" not in json.dumps(stage.schema)
    for j, (_, arm, *_) in stage.jobs.items():
        prompt = stage.prompts[j]
        assert all(
            x not in prompt
            for x in (
                "hidden-service",
                "q001",
                "dispatch",
                "truth",
                "A1",
                "first",
                "unseen",
            )
        )
        assert json.loads(prompt.splitlines()[-1]) == {
            key: {"service": "alpha", "evidence": NOTE} for key in r.SLOTS
        }
        peer = f"{int(j) + (1 if int(j) % 2 else -1):03}"
        other = stage.jobs[peer][1]
        assert r.RISK[arm] in prompt and r.RISK[other] not in prompt
        assert prompt.replace(r.RISK[arm], r.RISK[other]) == stage.prompts[peer]
    raw["q001", "A1"]["dispatch"] = "different"
    assert stage.seal() == r.build(raw, SERVICES).seal()
    raw["q001", "A1"]["evidence"] += "改动"
    assert stage.seal() != r.build(raw, SERVICES).seal()


def _mark(n=45, quote="", other=""):
    return {"score": n, "quote": quote, "other": other}


def test_quote_spans_names_and_scores_are_independent_and_no_prose_is_retained():
    raw = _answers()
    _, _, origin, *tickets = r.jobs(raw)["001"]
    raw[tickets[5], origin]["evidence"] = "缺beta-db计时"
    task = r.build(raw, SERVICES)
    answers = {
        "k9": _mark(1, "缺请求计时。", "beta"),
        "k7": None,
        "k6": _mark(4, "缺beta-db计时", "beta"),
        "k5": _mark(2, "缺请求计时", "alpha"),
        "k4": _mark(37, "缺计时", "hidden-service"),
        "k3": _mark(101, "缺请求计时", "beta"),
        "k2": _mark(100, "缺请求计时", "beta"),
        "k1": _mark(0),
    }
    decoded = task.decode("001", answers)
    assert decoded.keys() == {"items"}
    out = decoded["items"]
    assert [v["score"] for v in out] == [0, 100, None, 37, 2, 4, None, None, 1]
    assert out[0] == {
        "score": 0,
        "span": None,
        "other": None,
        "bad_quote": False,
        "bad_other": False,
    }
    k = NOTE.index("缺请求计时")
    assert out[1] == {
        "score": 100,
        "span": [k, k + 5],
        "other": "beta",
        "bad_quote": False,
        "bad_other": False,
    }
    assert out[2] == {**out[1], "score": None}
    assert out[3] == {
        "score": 37,
        "span": None,
        "other": None,
        "bad_quote": True,
        "bad_other": True,
    }
    assert out[4]["bad_other"] and out[4]["span"] == out[1]["span"]
    assert out[5]["bad_other"] and out[5]["span"] == [0, len("缺beta-db计时")]
    assert out[8]["span"] == [NOTE.index("缺请求计时。"), len(NOTE)]
    assert "缺请求" not in json.dumps(decoded, ensure_ascii=False)


@pytest.mark.parametrize("bad", [True, False, -1, 101, 11.0, "42", None])
def test_invalid_score_never_clamped_or_inferred(bad):
    page = {key: {"service": "alpha", "evidence": NOTE} for key in r.SLOTS}
    out = r.decode(page, {"k2": _mark(bad, "缺请求计时", "beta")}, SERVICES)["items"]
    assert out[1]["score"] is None and out[1]["other"] == "beta" and out[1]["span"]


@pytest.mark.parametrize(
    "quote,other", [(" ", " beta"), (True, 1), ("缺…计时", "Beta"), ("缺请求", "gamma")]
)
def test_invalid_fields_do_not_discard_valid_score(quote, other):
    page = {key: {"service": "alpha", "evidence": NOTE} for key in r.SLOTS}
    item = r.decode(page, {"k1": _mark(8, quote, other)}, SERVICES)["items"][0]
    assert item["score"] == 8 and item["bad_other"] and item["other"] is None
    assert item["bad_quote"] == (quote != "缺请求")


def test_reject_swapped_origins_and_bad_sources():
    raw = _answers()
    rec = raw.pop(("q001", "first"))
    with pytest.raises(ValueError):
        r.jobs(raw)
    with pytest.raises(ValueError):
        r.jobs({**raw, ("q001", "plain"): rec})
    raw["q001", "first"] = rec
    with pytest.raises(ValueError):
        r.build(raw, SERVICES[1:])
    with pytest.raises(ValueError):
        r.build(raw, SERVICES * 2)
    rec["evidence"] = " "
    with pytest.raises(ValueError):
        r.build(raw, SERVICES)
