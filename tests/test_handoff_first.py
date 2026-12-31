"""R403. The first decision receives neither future pages nor a previous answer."""

import json

import pytest

from scripts import handoff_first as r


def test_only_first_evidence():
    data = r.windows.verified()
    plan, task = r.prepare()
    assert plan == r.verified()
    assert task.model == "gpt-6.2-sol" and plan["seal"]["effort"] == "high"
    assert len(task.jobs) == 90
    for j, (k, stage) in task.jobs.items():
        assert stage == "first"
        payload = json.loads(task.prompts[j].rsplit("\n", 1)[-1])
        assert payload == {
            "候选": data["services"],
            "分界后累计秒数": {"60": data["pages"][k]["60"]},
        }


def test_bad_windows_or_leaks():
    for p in ({"180": []}, {"60": [{"case": "q001"}]}, {"60": ["inject_time"]}):
        with pytest.raises(ValueError):
            r.prompt(["x"], p)
    with pytest.raises(ValueError):
        r.prompt(["x"], {"60": []}, {"service": "x", "dispatch": "send"})


def test_large_numeric_score_is_preserved_but_identifiers_are_forbidden():
    p = {"metrics": [["x_latency", 2.5e17]], "trace": [], "samples": [600, 60]}
    prompt = r.prompt(["x"], {"60": p})
    assert json.loads(prompt.rsplit("\n", 1)[-1])["分界后累计秒数"]["60"] == p
    for bad in ("x_1234567890", "q001", "inject_time", "root_cause"):
        with pytest.raises(ValueError):
            r.prompt(["x"], {"60": {**p, "metrics": [[bad, 12.0]]}})


def test_only_old_selection_and_intent_exposed():
    pages = {
        w: {"trace": [], "metrics": [], "samples": [600, int(w)]} for w in ("60", "180")
    }
    p = {"service": "x", "dispatch": "hold", "evidence": "untrusted"}
    text = r.prompt(["x"], pages, p)
    assert "untrusted" not in text
    assert "60秒登记" not in r.prompt(["x"], pages)
    assert json.loads(text.rsplit("\n", 1)[-1])["60秒登记"] == {
        "service": "x",
        "dispatch": "hold",
    }
