"""Post-error recovery must be later, attributable and independently supported."""

from dataclasses import replace

import pytest

from scripts import priority_outcomes as grade
from scripts import priority_recovery as f


def call(**kw):
    args = {
        "pod_name": "service",
        "namespace": "boutique",
        "start_time": "-100",
        "end_time": "null",
    }
    return replace(
        f.Request(1, 2, 4, f.receipt.LOG, args, "bad_time", "none", True), **kw
    )


def test_delayed_visibility_and_second_change_cannot_masquerade_as_time_only():
    src = call()
    p = {**src.args, "end_time": None}
    candidate = call(
        number=2, turn=4, visible=5, outcome="returned", state="data", args=p
    )
    assert f.narrow(src, candidate)
    assert not f.narrow(src, replace(candidate, time_supported=False))
    for t in (2, 3):
        assert not f.later(src, replace(candidate, turn=t))
    assert not f.narrow(src, replace(candidate, args={**p, "limit": 6}))
    assert not f.later(src, replace(candidate, args={**p, "namespace": "elsewhere"}))
    assert not f.later(src, replace(candidate, args={**p, "pod_name": "other"}))


def test_unrecoverable_fields_and_new_scope():
    src = call(
        name=f.receipt.TABLE,
        args={"kind": "pods", "namespace": "boutique", "field_selector": "null"},
        outcome="selector",
    )
    other = replace(
        src,
        number=2,
        turn=4,
        visible=5,
        outcome="returned",
        args={**src.args, "field_selector": None},
    )
    assert f.narrow(src, other)
    assert not f.narrow(
        src, replace(other, args={**other.args, "columns": "different"})
    )
    assert not f.narrow(replace(src, args=None), other)


def test_distinct_responses_and_assignment_are_required():
    def peer(i, turn=2):
        return {"issued": i, "turn": turn, "narrow": True, "state": "data"}

    a = {"issued": 1, "visible": 2, "peers": [peer(3)]}
    b = {"issued": 2, "visible": 2, "peers": [peer(3)]}
    assert f.coverage([a, b], specific=True) == "some"
    a["peers"].append(peer(4, turn=4))
    assert f.coverage([a, b], specific=True) == "all"
    assert f.coverage([a, b], specific=True, immediate=True) == "some"
    a["peers"][1]["state"] = "empty"
    assert f.coverage([a, b], specific=False) == "some"


def test_exact_quotation_requires_unchanged_fields():
    source = call(outcome="missing_parameter")
    later = call(turn=4, outcome="returned")
    assert f.narrow(source, later)
    assert not f.narrow(source, replace(later, args={**source.args, "limit": 5}))


@pytest.mark.parametrize("variant", ["duplicate", "missing", "mismatch"])
def test_packet_checks_code_and_whole_answer(variant):
    text = "<<<回答开始 Q>>>\nanswer\n<<<回答结束 Q>>>"
    assert grade.bound(text, "Q", "answer")
    wrong = {
        "duplicate": text + text,
        "missing": "",
        "mismatch": text.replace("answer", "answer X"),
    }[variant]
    assert not grade.bound(wrong, "Q", "answer")


def test_checked_cases_and_grade_denominators():
    r = grade.verified()
    assert grade.recover() == r
    assert (
        r["pilot"]["counts"]["all"]["pass"],
        r["learn"]["counts"]["all"]["pass"],
    ) == (8, 16)
    assert r["combined"]["exact"]["n"] == 23
    assert r["combined"]["broad"]["all"]["n"] == 16
    assert r["combined"]["narrow"]["all"]["n"] == 1
    assert r["excluding_fv01"]["all"]["n"] == 39
    assert r["exact_calls"]["specific_data"] == {"quote": 1}
