from copy import deepcopy

import pytest

from scripts import dispatch_policy as p


@pytest.fixture
def packet():
    ids = [f"q{i:03}" for i in range(1, 21)]
    rows = {
        k: {r: {"service": "web", "dispatch": "send", "word": False} for r in p.SOURCES}
        for k in ids
    }
    truth = {k: {"service": "cart" if k in ("q002", "q008") else "web"} for k in ids}
    votes = {(k, r): {"A": [0, 0], "B": [0, 0]} for k in ids for r in p.SOURCES}
    return rows, truth, votes


def test_source_specific_lottery_and_independent_union(packet):
    rows, truth, _ = packet
    saved = deepcopy(rows)
    out = p.score(rows, truth)
    assert rows == saved and not out["skip_models"]
    assert not out["advance"] and out["gate"] is None
    first = out["sources"]["first"]
    assert first["send"] == 20 and first["budget"] == first["wrong"] == 2
    assert first["methods"]["word"]["selected"] == ["q001", "q014"]
    assert out["sources"]["A1"]["methods"]["word"]["selected"] == ["q017", "q005"]
    assert first["methods"]["none"]["remaining"] == 2
    assert first["methods"]["none"]["reviewed"] == 0
    assert first["methods"]["random"]["tie_expected"] == 0.2
    for m in ("random", *p.RULES):
        stage = out["stages"]["later"]["methods"][m]
        assert stage["tie_expected"] == pytest.approx(2 * (1 - 0.9**4))
        assert stage["caught"] == 0
    backward = p.score(dict(reversed(rows.items())), truth)
    assert backward == out


def test_skip_requires_one_rule_covering_all_wrong_occurrences(packet):
    rows, truth, _ = packet
    for k in ("q002", "q008"):
        for rec in rows[k].values():
            rec["word"] = True
    assert p.score(rows, truth)["skip_models"]
    rows["q008"]["A1"]["word"] = False
    out = p.score(rows, truth)
    assert not out["skip_models"]
    assert out["stages"]["later"]["methods"]["word"]["caught"] == 2
    assert out["sources"]["A1"]["methods"]["word"]["remaining"] == 1


def test_send_only_denominators_frequency_and_empty_groups(packet):
    rows, truth, _ = packet
    for i, entries in enumerate(rows.values(), 1):
        entries["A1"]["dispatch"] = "hold"
        entries["first"]["service"] = "cart" if i >= 10 else "web"
        if i > 11:
            entries["first"]["dispatch"] = "hold"
    out = p.score(rows, truth)
    first = out["sources"]["first"]
    assert first["send"] == 11 and first["budget"] == 2
    assert set(first["methods"]["rare"]["selected"]) == {"q010", "q011"}
    assert first["methods"]["common"]["tie_expected"] == pytest.approx(4 / 9)
    empty = out["sources"]["A1"]
    assert empty["budget"] == empty["send"] == empty["wrong"] == 0
    assert all(not item["selected"] for item in empty["methods"].values())


def test_only_wrong_occurrences_can_be_caught(packet):
    rows, truth, _ = packet
    rows["q002"]["A1"].update(service="cart", word=True)
    rows["q002"]["A2"]["dispatch"] = "hold"
    out = p.score(rows, truth)
    assert out["sources"]["A1"]["methods"]["word"]["delayed"] == 2
    later = out["stages"]["later"]["methods"]
    assert later["word"]["caught"] == 0
    assert later["random"]["tie_expected"] == pytest.approx(
        (1 - 0.9**2) + (1 - 0.9**3 * 17 / 19)
    )


@pytest.mark.parametrize("bad", [None, -1, 101, True, 3.5])
def test_incomplete_or_invalid_beats_no_valid_pair(packet, bad):
    rows, truth, votes = packet
    votes["q001", "first"]["A"] = [100, bad]
    votes["q002", "first"]["A"] = [11, 11]
    votes["q008", "first"]["A"] = [21, 0]
    out = p.score(rows, truth, votes=votes)
    a = out["sources"]["first"]["methods"]["A"]
    assert a["selected"] == ["q002", "q008"]
    assert a["caught"] == 2 and a["delayed"] == 0
    assert not out["gate"]["not_below_A"]


def test_final_tie_straddles_cutoff_and_incomplete_can_fill_budget(packet):
    rows, truth, votes = packet
    for k in rows:
        votes[k, "first"]["A"] = [None, 100]
    votes["q002", "first"]["A"] = [0, 0]
    votes["q002", "first"]["B"] = [100, 0]
    for k in ("q003", "q004", "q008"):
        votes[k, "first"]["B"] = [50, 0]
    first = p.score(rows, truth, votes=votes)["sources"]["first"]["methods"]
    assert first["A"]["selected"] == ["q002", "q001"]
    assert first["A"]["tie_expected"] == pytest.approx(1 + 1 / 19)
    assert first["B"]["tie_expected"] == pytest.approx(1 + 1 / 3)


def test_advancement_requires_both_stages_and_beating_each_rule(packet):
    rows, truth, votes = packet
    for k in ("q002", "q008"):
        for r in p.SOURCES:
            votes[k, r]["B"] = [70, 70]
    out = p.score(rows, truth, votes=votes)
    assert out["advance"] and out["totals"]["B"] == 4
    assert out["stages"]["later"]["methods"]["B"]["caught_cases"] == ["q002", "q008"]
    for k in ("q002", "q008"):
        votes[k, "first"]["B"] = [0, 0]
    out = p.score(rows, truth, votes=votes)
    assert out["gate"]["ahead"] and not out["gate"]["above_random"]
    assert not out["advance"]
    rows["q002"]["A1"]["word"] = rows["q008"]["A1"]["word"] = True
    assert not p.score(rows, truth, votes=votes)["gate"]["ahead"]


def test_missing_vote_packet_is_not_a_planned_missing_read(packet):
    rows, truth, votes = packet
    votes.pop(("q001", "first"))
    with pytest.raises(ValueError):
        p.score(rows, truth, votes=votes)
