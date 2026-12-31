import json

import pytest

from scripts import dispatch_intake as d


def test_frozen_inputs_and_windows():
    plan = d.verified()
    assert plan["seal"]["model"] == "gpt-6.2-sol"
    assert len(plan["jobs"]) == 22
    for v in plan["meta"].values():
        assert v["cut"] <= 8 < v["total"]
        assert all(n <= v["cut"] or n >= 101 for n in v["usable"])
        assert all(v["cut"] < n <= v["total"] for n in v["add"])


def test_no_future_pages_or_hidden_key():
    docs = {"X": {"base": {"ticket": "same"}, "extra": {"late": "not-yet-returned"}}}
    meta = {"X": {"usable": [0, 1, 101], "add": [19]}}
    first = d.stage(docs, meta)
    assert len(first.jobs) == 2
    assert len(set(first.prompts.values())) == 1
    assert all("not-yet-returned" not in x for x in first.prompts.values())
    review = d.stage(docs, meta, {("X", 1): []})
    assert len(review.jobs) == 2
    for key, (s, a, i) in review.jobs.items():
        assert (s, i) == ("X", 1)
        obj = json.loads(review.prompts[key].rsplit("\n", 1)[1])
        assert obj["原登记"] == []
        late = {
            "entries": [
                {
                    "service": "adservice",
                    "mechanism": "app",
                    "action": "dispatch",
                    "page": 19,
                }
            ],
            "retract": [],
        }
        if a == "B":
            assert obj["补充"] == docs["X"]["extra"]
            assert review.decode(key, late) == late
        else:
            assert "补充" not in obj
            with pytest.raises(ValueError):
                review.decode(key, late)
