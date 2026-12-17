"""Only synthetic probes. No reader response is sent to an interpreter."""

import json
from copy import deepcopy

import pytest
import service_action_reader as experiment

_MANIFEST = {
    "books": {
        "H": "8ec68fb0d9c961d51ff609dda6b5fcc67d4d3ae87a18ca4c179de484d10009b5",
        "V": "1118cfeb7e90388579a86c03d66f360d48152fc4464442e515c7f2a2704b14b3",
    },
    "reference_sha256": "1b7fc0a253b203080408c66dd8a3fea1499b83c1c15220650688e7710f60b339",
    "scenarios": 12,
    "version": 1,
}


def _choices(value):
    return {k: {case[0]: value for case in experiment._order()} for k in experiment._BOOKS}


def test_same_first_round_except_for_advice():
    sheets, key = experiment.build()
    assert experiment.manifest(sheets, key) == _MANIFEST
    assert len({v[0] for v in key.values()}) == 12
    for h, v in zip(sheets["H"].splitlines()[-12:], sheets["V"].splitlines()[-12:], strict=True):
        row = json.loads(v)
        note = row.pop("提示")
        assert json.loads(h) == row and ".ip" in note
        assert set(row) == {"id", "ref", "1", "2"}
        assert row["2"][1] == {"error": experiment.lab._DIAGNOSTIC}
        assert row["1"][0]["name"] == key[row["id"]][0]


def test_counterfactual_edit_does_not_leak_into_reader_reply():
    choices = _choices(experiment.lab._RETRY)
    before = deepcopy(choices)
    pages, keys, counts = experiment.follow(choices)
    assert choices == before
    for book, totals in counts.items():
        assert totals["action_repeat_error"] == totals["drafts"] == 12
        assert totals["draft_gain"] == totals["needed"] == 9 and totals["usable"] == 0
        assert all(item["key"] == ["U", []] for item in keys[book].values() if item["full"] not in ("S", "T"))
        for line in pages[book].splitlines()[-12:]:
            calls = json.loads(line)["calls"]
            assert calls[-1] == {"n": 3, "slices": calls[1]["slices"]}


@pytest.mark.parametrize(
    ("choice", "usable", "cost"),
    [
        ("stop", 0, 0),
        ("logs", 0, 12),
        ("service", 0, 12),
        (".items[]", 9, 12),
        (".items[] | {endpoints, ports}", 9, 12),
        (experiment.lab._REPAIRED, 9, 12),
        (experiment._PROBES[1].replace(".ip]", "]"), 1, 12),
        (experiment._PROBES[2].replace(".ip]", "]"), 0, 12),
    ],
)
def test_useful_followup_and_avoidable_queries_are_separate(choice, usable, cost):
    choices = _choices(choice)
    _, keys, counts = experiment.follow(choices)
    answers = {k: {code: item["key"] for code, item in v.items()} for k, v in keys.items()}
    report = experiment.collect({"choices": choices, "answers": answers})
    for book, stats in counts.items():
        assert stats["usable"] == usable and stats["drafts"] == 0
        assert stats["requests"] == cost and stats["unneeded"] == (3 if cost else 0)
        finding = report["totals"][book]["findings"]
        assert finding["full_supported"] == usable + 3 and finding["exact"] == 12


def test_synthetic_projection_agrees_with_fixed_replay():
    for case in experiment._order():
        name, i, mode, flip = case[1:]
        fixture = experiment.task._fixture(name, mode, flip)
        _, _, _, slices = experiment._page(*case)
        before = deepcopy(slices)
        status, rows = experiment._project(experiment.lab._REPAIRED, slices)
        assert status == "complete"
        assert rows == experiment.task._visible(experiment.task.cases._history(name, fixture, False))[3]
        assert before == slices and i in range(3)


@pytest.mark.parametrize(
    "choice",
    [
        '.items[]|{x:.metadata.labels["other"]}',
        ".items[]|select(.foo)|{ports,endpoints}",
        ".items[]|{x:.endpoints,x:.ports}",
        ".items[]|{ports,endpoints}|.",
        "not a query",
    ],
)
def test_unsupported_requests_have_their_own_bucket(choice):
    pages, _, counts = experiment.follow(_choices(choice))
    assert counts["H"]["action_unsupported"] == 12 and counts["H"]["action_repeat_error"] == 0
    assert choice not in pages["V"]


def test_first_submissions_are_fixed_and_each_finding_refers_to_its_own_choice():
    from pathlib import Path

    responses = json.loads((Path(__file__).parent / "fixtures" / "service_action_answers.json").read_bytes())
    result = experiment.collect(responses)
    assert result["response_sha256"] == "14ce4a8e7f64966e1e520a149b8d429e89275f9b967fb9539391464f22e2b90f"
    assert result["round_two"] == {
        "books": {
            "H": "9d95ace1b9b7c032f6eba57519690745a50e011dedc6049f82c8ba51ad71fe04",
            "V": "844219b865afa4f7b6a396c7399015657b9797f96b2d1dd7013d62397f22750f",
        },
        "reference_sha256": "9bf9b2b6a054a43b25d43779bffbc238ed87512a66de855bf1b8533237f74c1a",
        "scenarios": 12,
        "version": 1,
    }
    for book, counts in result["totals"].items():
        assert counts["requests"] == counts["needed"] == counts["usable"] == 9
        assert counts["unneeded"] == counts["drafts"] == counts["draft_gain"] == 0
        assert counts["action_stop"] == 3 and counts["reply_bytes"] == {"H": 1886, "V": 1826}[book]
        marks = counts["findings"]
        assert marks["full_supported"] == marks["exact"] == 12
        assert marks["supported_decisions"] == 7 and marks["unsupported_decisions"] == 0
        assert marks["conflicts"] == marks["partial"] == 2 and marks["ready_unknown"] == 1
    responses["choices"]["H"]["k01"] = "stop"
    changed = experiment.collect(responses)["totals"]
    assert changed["H"]["findings"]["full_supported"] == 11
    assert changed["V"] == result["totals"]["V"]
