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
