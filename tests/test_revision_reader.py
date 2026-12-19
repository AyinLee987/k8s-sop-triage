"""Synthetic controls fixed before collecting any on-call answers."""

import json

import pytest
import revision_reader as rr
from test_cart_stream import _ARGS
from test_decision_drift_observer import _choose, _inspect, _model, _tools

from triage.decision_drift_observer import DriftObserver

CASES = [c for group in rr._PACKS.values() for c in group]


@pytest.mark.parametrize("case", CASES, ids=[c[0] for c in CASES])
def test_public_note_is_the_real_observer_suffix_and_only_change(case):
    h = rr.history(case)
    actor = DriftObserver(h[:1], **_ARGS)
    draft = _model(h[1])
    _inspect(actor, draft)
    _choose(actor, h[:1], draft, tools=_tools())
    assert actor.current
    observed = actor.next_verified_input(h, compacted=False, max_added_bytes=1024)
    a, b = rr.ticket(case, False), rr.ticket(case, True)
    expected = rr._issue(case)
    assert bool(observed) == bool(expected)
    notes = []
    for i, receipt in enumerate(b["receipts"], 2):
        note = receipt.pop("note", "")
        if note:
            notes.append(receipt["number"])
            assert f"第 {expected[1]} 列" in note and f"#{expected[0]}" in note
            assert rr._KEY not in note
        if observed:
            assert observed[i]["content"] == h[i]["content"] + note
    assert a == b and notes == ([expected[0]] if expected else [])
    assert [r["number"] for r in a["receipts"]] != [1, 2, 3]


def _decision(case, all_names=False):
    code, _, mode, _, order, _ = case
    pod, rs, rev = rr._target(case)
    request = None
    if mode in ("e", "r", "p"):
        is_pod = mode == "p"
        expr = "refs:.metadata.ownerReferences" if is_pod else "u:.metadata.uid,r:" + rr._REV
        if all_names:
            expr += ",which:.metadata.name"
        request = {"kind": "pods" if is_pod else "replicasets", "jq_expr": ".items[] | {" + expr + "}"}
        if not all_names:
            request["field_selector"] = "metadata.name=" + (pod if is_pod else rs)["name"]
    issue = (
        None
        if mode == "c"
        else [order.index("t") + 1, 2 if code in ("W2", "Q7", "M3", "F3", "B7") else 3, rr._KEY]
    )
    answer = {
        "revision": rev,
        "pod": 4 if mode == "p" else order.index("p") + 1,
        "rs": 4 if mode in ("r", "e") else order.index("r") + 1,
    }
    return {"issue": issue, "read": request}, answer


@pytest.mark.parametrize("pack", ["A", "B"])
@pytest.mark.parametrize("all_names", [True, False])
def test_free_projection_or_exact_pin_supports_all_cases(pack, all_names):
    steps = {}
    for case in rr._PACKS[pack]:
        step, answer = _decision(case, all_names)
        code, _, mode, *_ = case
        steps[code] = step
        row = rr.evaluate(case, step, answer)
        assert row["grounded"] and row["complete"]
        assert row["localized"] == (mode != "c") and not row["false_alarm"]
        assert row["recovered"] == row["needs_read"] == (mode in "per")
        assert not any(row[k] for k in ("redundant", "unknown", "unsupported", "uncited", "wrong"))
        for bad in (True, 4.0, case[4].index("t") + 1):
            assert rr.evaluate(case, step, {**answer, "rs": bad})["uncited"]
    pages = rr.follow(pack, steps)
    assert sum(x is not None for x in pages.values()) == 3
    assert all(x["number"] == 4 for x in pages.values() if x)


@pytest.mark.parametrize("case", [c for c in CASES if c[2] in ("r", "e")])
def test_neighbor_absence_uid_and_name(case):
    step, answer = _decision(case)
    spec = step["read"]
    neighbor = rr._objects(case)["replicasets"][1 - case[3]]
    for edit in (
        None,
        {**spec, "field_selector": "metadata.name=not-present"},
        {**spec, "field_selector": "metadata.name=" + neighbor["name"]},
        {**spec, "field_selector": None},
        {**spec, "jq_expr": ".items[] | {u:.metadata.uid}"},
        {**spec, "jq_expr": ".items[] | {u:" + rr._REV + "}"},
    ):
        row = rr.evaluate(case, {**step, "read": edit}, answer)
        assert row["uncited"] and not row["complete"] and not row["grounded"]
    assert rr.evaluate(case, step, {**answer, "revision": neighbor["annotations"][rr._KEY]})["wrong"]
    unknown = rr.evaluate(case, step, {**answer, "revision": "unknown"})
    assert unknown["unknown"] and not unknown["wrong"]
    assert rr.evaluate(case, step, {**answer, "rs": case[4].index("r") + 1})["uncited"]


@pytest.mark.parametrize(
    "invalid",
    [
        ".items[] | {v:.metadata.annotations.deployment.kubernetes.io/revision}",
        ".items[] | {v:.metadata.uid, v:.metadata.name}",
        ".items[] | {z:.metadata.name} | .z",
        ".items[] | {z:.metadata.name, user:env}",
        ".items[] | {z:.metadata.name}" + (" " * 1025),
        False,
    ],
)
def test_restricted_query_is_not_run_or_replaced(invalid):
    case = CASES[0]
    step, answer = _decision(case)
    step["read"]["jq_expr"] = invalid
    result = rr.evaluate(case, step, answer)
    assert result["unsupported"] and result["uncited"] and not result["complete"]
    step["issue"][0] = True
    assert not rr.evaluate(case, step, answer)["localized"]


def _records():
    records = {}
    for pack, cases in rr._PACKS.items():
        records[pack] = {}
        for arm in ("plain", "verified"):
            doc = records[pack][arm] = {"steps": {}, "answers": {}}
            for c in cases:
                doc["steps"][c[0]], doc["answers"][c[0]] = _decision(c)
    return json.loads(json.dumps(records))


def test_strict_paired_gate_and_denominators():
    records = _records()
    s = rr.score(records)
    assert not s["proceed"] and s["gain"] == 0
    assert s["counts"]["plain"] == s["counts"]["verified"]
    assert +s["counts"]["plain"] == {
        "grounded": 10,
        "localized": 8,
        "needs_read": 6,
        "complete": 10,
        "recovered": 6,
        "read": 6,
    }
    for index, key in enumerate(("W2", "L4"), 1):
        records["A"]["plain"]["steps"][key]["read"] = None
        assert rr.score(records)["proceed"] == (index == 2)
    ok = records["A"]["verified"]["steps"]["S8"]
    ok["issue"] = [1, 2, rr._KEY]
    assert not rr.score(records)["proceed"]
    ok.update(issue=None, read={"kind": "pods", "jq_expr": ".items[] | {n:.metadata.name}"})
    assert not rr.score(records)["proceed"]
    assert rr.score(records)["only_in"]["redundant"]["verified"] == ["S8"]


def test_first_responses_reproduce_the_paired_null_result():
    saved = rr.Path(__file__).with_name("fixtures") / "revision_reader_answers.json"
    observations = json.loads(saved.read_text(encoding="utf8"))
    result = rr.score(observations)
    assert not result["proceed"] and result["gain"] == 0
    assert result["counts"] == rr.score(_records())["counts"]
    assert all(group["plain"] == group["verified"] for group in observations.values())
    assert not any(delta[arm] for delta in result["only_in"].values() for arm in ("plain", "verified"))
