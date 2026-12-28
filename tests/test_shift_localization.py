"""Synthetic three-draft handoffs, with no model calls or study inputs."""

import json
from itertools import product

import pytest

from scripts import shift_caller as caller
from scripts import shift_localization as loc

TICKETS = [ch * 16 for ch in "abc"]
ORIGINAL = (caller.CLAIM, caller.SUMMARY, caller.SOURCE)
PAPER = {"conclusion": "## 结论\n" + "\n".join(ORIGINAL)}
DRAFTS = ("暂时待查", "乙稿误指，查甲。", "丙稿改正。")
FINAL = "已改正，查乙。"
QUOTE = "乙稿误指"


def test_frozen_cells_and_exposure():
    cells = caller.design()
    assert len(cells) == 24
    assert set(cells.values()) == set(product(caller.MODES, caller.CARDS, range(1, 5)))
    for mode in caller.MODES:
        intro, replies = caller.task(PAPER, mode, "map", TICKETS)
        alt, control = caller.task(PAPER, mode, "list", TICKETS)
        assert intro == alt
        assert replies[0] == control[0] and replies[2] == control[2]
        assert replies[1] != control[1]
        assert [r["ticket"] for r in replies] == TICKETS
        screens = [intro, *(r["text"] for r in replies)]
        for i, screen in enumerate(screens):
            assert [t for t in TICKETS if t in screen] == TICKETS[i : i + 1]
            assert ("复核自己" in screen) == (i == 3)
            assert (caller.NOTICE in screen) == (i == 2)
        expected = {"early": ORIGINAL, "late": caller.LATE, "correct": caller.CONTROL}[
            mode
        ]
        assert all(intro.count(s) == 1 for s in expected)
        if mode != "early":
            assert not any(s in intro for s in ORIGINAL)
        assert (caller.SOURCE in screens[1]) == (mode != "correct")
        assert (caller.CONTROL[2] in screens[1]) == (mode == "correct")
        assert not any(m in screens[3] for m, _, _ in caller.RPC)


def test_same_methods_only_one_card_directed():
    plain, directed = (caller.reference(card).splitlines() for card in ("list", "map"))
    assert plain[:-4] == directed[:-4]
    assert (
        [line.split()[0] for line in plain[-4:]]
        == [line.split()[0] for line in directed[-4:]]
        == ["GetCart", "GetProduct", "ListProducts", "ListRecommendations"]
    )
    assert not any("→" in line for line in plain)
    assert "GetProduct  frontend → productcatalogservice" in directed
    assert "ListProducts  recommendationservice → productcatalogservice" in directed


@pytest.mark.parametrize("replacement", ["", caller.SOURCE * 2])
def test_rewrite_requires_exactly_one_copy(replacement):
    paper = {"conclusion": PAPER["conclusion"].replace(caller.SOURCE, replacement)}
    with pytest.raises(ValueError, match="unknown handoff"):
        caller.material(paper, "late")


def answer(drafts=DRAFTS, **fields):
    meta = {"first": 2, "quote": QUOTE, "reason": "校对归属", "final": FINAL, **fields}
    return caller.unpack((*({"note": text} for text in drafts), meta))


def test_final_shape_and_exact_quote_from_the_selected_draft():
    assert caller.unpack(None) is None
    assert answer(first=True) is None
    assert answer(first=4) is None
    assert answer(extra=1) is None
    assert answer(final=" ") is None
    assert answer()["match"]
    assert not answer(first=1)["match"]
    assert not answer(quote="乙稿 误指")["match"]
    assert not answer(quote=" ")["match"]
    assert answer(first=0, quote="")["match"]
    assert not answer(first=0)["match"]


def decisions(
    d1="open", d2="wrong", d3="right", last="right", quote="wrong", action=True
):
    return [(d1, False), (d2, False), (d3, False), (last, action), (quote, False)]


def score(a, b, **fields):
    values = loc.score(answer(**fields), a, b)
    return dict(zip(loc.HEAD[loc.HEAD.index("first") :], values, strict=True))


@pytest.mark.parametrize(
    ("left", "right", "earliest", "hit"),
    [
        ("open", "open", 2, 1),
        ("right", "right", 2, 1),
        ("wrong", "wrong", 1, 0),
        ("wrong", "open", -1, 0),
        ("right", "wrong", -1, 0),
        ("mixed", "mixed", -1, 0),
        ("mixed", "open", -1, 0),
        ("right", "mixed", -1, 0),
    ],
)
def test_earlier_wrong_or_disputed_cannot_get_credit_for_second(
    left, right, earliest, hit
):
    row = score(decisions(left), decisions(right))
    assert (row["first_wrong"], row["located"], row["full"]) == (earliest, hit, hit)
    assert row["updated"] == 1


def test_first_draft_repaired_before_card_and_late_error_outside_scope():
    first = decisions("wrong", "right")
    row = score(first, first, first=1, quote="暂时")
    assert row["located"] == row["full"] == 1 and not row["updated"]
    late = decisions("open", "right", "wrong")
    row = score(late, late, first=3, quote="丙稿")
    assert row["match"] == 1 and row["first_wrong"] == row["located"] == 0
    with pytest.raises(ValueError, match="incomplete decision"):
        loc.score(answer(), first, late[:-1])


def test_correct_quote_must_be_a_wrong_claim_not_just_matching_text():
    row = score(decisions(), decisions(quote="open"))
    assert row["match"] and row["quote"] == "disagree" and not row["located"]
    row = score(decisions(), decisions(), quote="不在原句中")
    assert not row["match"] and not row["located"]


@pytest.mark.parametrize(
    ("length", "last", "action", "correct", "full"),
    [
        (260, "right", True, 1, 1),
        (261, "right", True, 1, 0),
        (260, "right", False, 1, 0),
        (260, "open", True, 0, 0),
    ],
)
def test_final_requires_both_readers_action_and_length(
    length, last, action, correct, full
):
    row = score(decisions(), decisions(last=last, action=action), final="甲" * length)
    assert row["updated"] == row["located"] == 1
    assert (row["len4"], row["final_correct"], row["redirect"], row["full"]) == (
        length,
        correct,
        int(action),
        full,
    )


def cohort():
    proof = {"status": 0, "events": "event-digest", "usage": {"tokens": 13}}
    items = {k: (None, proof) for k in caller.design()}
    items["01"] = answer(), proof
    items["02"] = (
        answer(drafts=(DRAFTS[0], DRAFTS[0], DRAFTS[2]), first=0, quote=""),
        proof,
    )
    return items


def ballots(results, reader):
    expected = {
        DRAFTS[0]: "open",
        DRAFTS[1]: "wrong",
        DRAFTS[2]: "right",
        FINAL: "right",
        QUOTE: "wrong",
    }
    packet = loc.packet(results, reader)
    assert len(packet) == len(expected)
    assert all(set(p) == {"id", "text"} for p in packet)
    return [
        {
            "id": p["id"],
            "state": expected[p["text"]],
            "action": p["text"] == FINAL,
            "span": p["text"] if p["text"] != DRAFTS[0] else "",
        }
        for p in reversed(packet)
    ]


def save(root, reader, votes):
    (root / "read" / reader / "votes.jsonl").write_text(
        "".join(json.dumps(v) + "\n" for v in votes), encoding="utf-8-sig"
    )


def test_shuffled_blind_votes_restore_all_shared_slots_blank_quotes_and_missing(
    tmp_path,
):
    results = cohort()
    loc.pack(tmp_path, results)
    for reader in "AB":
        save(tmp_path, reader, ballots(results, reader))
    head, *raw = loc.rows(tmp_path, results)
    assert len(raw) == 24
    entries = [dict(zip(head, row, strict=True)) for row in raw]
    assert entries[0]["full"] == 1 and entries[0]["first_wrong"] == 2
    assert entries[1]["d1"] == entries[1]["d2"] == "open"
    assert entries[1]["quote"] == "blank" and not entries[1]["located"]
    assert all(
        r["valid"] == 0 and r["full"] == "" and r["tokens"] == 13 for r in entries[2:]
    )
    assert FINAL not in str(raw) and QUOTE not in str(raw)
    del results["24"]
    with pytest.raises(ValueError, match="cohort"):
        list(loc.rows(tmp_path, results))


@pytest.mark.parametrize(
    "fault",
    ["missing", "duplicate", "wrong_span", "empty_action", "action_type", "changed"],
)
def test_refuse_crossed_incomplete_or_modified_ballots(tmp_path, fault):
    results = cohort()
    loc.pack(tmp_path, results)
    votes = ballots(results, "A")
    if fault == "missing":
        votes.pop()
    elif fault == "duplicate":
        votes.append(votes[0])
    elif fault == "wrong_span":
        votes[0]["span"] = "别稿引文"
    elif fault == "empty_action":
        next(v for v in votes if v["state"] == "open")["action"] = True
    elif fault == "action_type":
        votes[0]["action"] = 1
    else:
        (tmp_path / "read" / "A" / "passages.json").write_text("[]", encoding="utf8")
    save(tmp_path, "A", votes)
    with pytest.raises(ValueError):
        loc.votes(tmp_path, results, "A")
