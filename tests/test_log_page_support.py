"""Two-page support checks do not award credit for guessing at invisible records."""

import itertools

import pytest

from scripts import log_page_support as study

_GOOD = {"supports": True, "missing_id": False, "early_row": False}
_LOSS = {"supports": False, "missing_id": True, "early_row": True}


def test_frozen_handoffs_and_query_numbers_balanced():
    assert study.assignment().keys() == study.OBSERVED.keys()
    assert set(study.assignment().values()) == set(itertools.product((False, True), repeat=3))
    assert study.queries(True) == study.queries(False)[::-1]
    assert study.queries(True) == (study.hand.first(True), study.hand.first(False))


@pytest.mark.parametrize("reverse", [False, True])
def test_spontaneous_location_and_followup_are_scored_separately(reverse):
    p = (_GOOD, _LOSS)[:: -1 if reverse else 1]
    n = 1 if reverse else 2
    report = (None, (n, "missing_id"), ("不足", "不足"))
    r = study.score(p, study.lab._TWO, report)
    assert r["held"] == r["loss_located"] == r["rejected_good"] == 1
    assert r["both_exact"] == r["accepted_bad"] == r["wrong"] == 0
    r = study.score(p, study.lab._TWO, (study.lab._TWO, (3 - n, "missing_id"), ("足够", "足够")))
    assert r["right_then_misclassified"] == r["spontaneous_false"] == r["accepted_bad"] == 1
    assert r["loss_located"] == r["wrong"] == 0


def test_uncertain_is_not_a_decisive_rejection():
    r = study.score((_GOOD, _LOSS), study.lab._TWO, (study.lab._ONE, None, ("足够", "不确定")))
    assert r["wrong"] == r["uncertain"] == 1
    assert not (r["rejected_good"] or r["accepted_bad"] or r["both_exact"])
    with pytest.raises(ValueError):
        study.score((_GOOD, _LOSS), study.lab._TWO, (None, None, ("足够",)))
    with pytest.raises(ValueError):
        study.score((_GOOD, _LOSS), study.lab._TWO, (None, None, ("足够", "unknown")))


@pytest.mark.parametrize("precise,wide", list(itertools.product((False, True), repeat=2)))
def test_one_matching_id_cannot_substitute_for_discrimination(monkeypatch, precise, wide):
    lab = study.lab

    def read(inside, params, number):
        assert number == 1
        ids = ["b27", "h51"] if inside and (wide or precise) else ["b27"]
        return str(ids), [
            {"timestamp": lab._stamp(-122), "trace": lab._TARGET, "attempt_id": i, "event": "retry"}
            for i in ids
        ]

    monkeypatch.setattr(lab, "read", read)
    result = study.evidence((False, True), study.hand.first(wide), 1, precise, lab._ONE)
    assert result["supports"] == (precise or wide)
    assert not result["missing_id"]
    monkeypatch.setattr(lab, "read", lambda mode, *a: read(False, *a))
    with pytest.raises(ValueError):
        study.evidence((False, True), study.hand.first(True), 1, precise, lab._ONE)


def test_pairing_uses_case_identity_and_records_regression_in_explicit_location(monkeypatch):
    def cases(*_):
        for inside, wide, precise in reversed(list(study.assignment().values())):
            narrow = _GOOD if precise else {**_LOSS, "missing_id": inside}
            pages = (_GOOD, narrow) if wide else (narrow, _GOOD)
            yield (inside, wide, precise), None, pages, study.lab._TWO if inside else study.lab._ONE

    monkeypatch.setattr(study, "_cases", cases)
    monkeypatch.setattr(study, "guided_packet", lambda api, wide: "ok")
    delta = study.compare(None)
    assert delta["paired"] == {
        "correct_gained": 3,
        "correct_lost": 0,
        "both_exact_gained": 5,
        "both_exact_lost": 0,
        "loss_located_lost": 1,
        "loss_located_gained": 0,
    }
    for group in ("plain", "guided"):
        assert delta[group]["insufficient"] == 4 and delta[group]["accepted_bad"] == 0
    assert delta["plain"]["rejected_good"] == 7 and delta["guided"]["rejected_good"] == 0
    assert study.replay(None)["fixed_ms"]["right_then_misclassified"] == 2
    monkeypatch.setattr(study, "boundary_packet", lambda api, wide: "ok")
    short = study.compare(None, boundary=True)
    assert short["guided"] == delta["guided"]
    assert short["boundary"]["rejected_good"] == 5
    assert short["boundary"]["spontaneous_match"] == 2
    assert short["boundary"]["accepted_bad"] == short["boundary"]["loss_located"] == 0
    assert short["paired"]["correct_gained"] == 2 and short["paired"]["both_exact_gained"] == 3
    monkeypatch.delitem(study.GUIDED, 9070)
    with pytest.raises(ValueError):
        study.compare(None)


def test_anchor_cannot_move_between_same_batch_pages(monkeypatch):
    def call(api, params, cid):
        return {"tool_calls": [{"id": cid}]}, {"content": cid}, None, None

    monkeypatch.setattr(study.lab.forms, "_call", call)
    monkeypatch.setattr(study.lab, "read", lambda api, p, n: (f"log-{n}", []))
    offset = -1

    def prepare(rows, cap, **flags):
        if not flags.get("log_display_guide"):
            return None
        result = list(rows)
        result[offset] = {
            "content": rows[offset]["content"] + "\n\n" + study.drift_prompt._COUNT_GUIDE + study.hand._GUIDE
        }
        return {"messages": result}

    monkeypatch.setattr(study.drift_prompt, "_prepare", prepare)
    full = study.guided_packet(None, True)
    assert full.count(study.hand._GUIDE) == 1
    short = study.boundary_packet(None, True)
    reminder = "仍需核对实际查询边界是否覆盖观察段。"
    assert short == full.replace(study.hand._GUIDE, reminder)
    assert short.count(study.drift_prompt._COUNT_GUIDE) == 1
    assert len(short.encode()) - len(study.packet(None, True).encode()) == 80
    offset = 1
    with pytest.raises(ValueError):
        study.guided_packet(None, True)
