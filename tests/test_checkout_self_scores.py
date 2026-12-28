from collections import Counter

import pytest

from scripts import checkout_self_review as t
from scripts import checkout_self_scores as s
from triage import shift_receipt as gate

TICKETS = [f"{i:016x}" for i in range(3)]


def test_no_reveal_or_order_change():
    seen = {}
    counts = Counter()
    for arm, first, mode, n in t.design().values():
        before, replies = t.task((arm, first, mode, n), TICKETS)
        assert gate.valid_replies(replies)
        assert len(replies) == 3
        second, review, last = [r["text"] for r in replies]
        assert t.REVIEW[arm] in review
        assert not any(k in before + second + last for k in t.REVIEW.values())
        t.h.safe(t.h.encode(replies))
        t.h.safe(before)
        (other,) = [topic for topic in t.TOPICS if topic != first]
        for topic, piece in [(first, before), (other, second)]:
            assert t.MATERIAL[topic] in piece
            assert t.OPINION[topic][mode in (topic, "both")] in piece
        prior = (before, second, last)
        assert seen.setdefault((first, n), prior) == prior
        counts[arm, first, mode] += 1
    assert len(seen) == 12
    assert len(t.design()) == 24
    assert sorted(counts.values()) == 12 * [1] + 4 * [3]


def answer(q="old", i=1):
    return t.unpack(
        [{"note": text} for text in ("old text", "new text", "third")]
        + [{"final": "last", "issues": [{"first": i, "quote": q, "reason": "why"}]}]
    )


@pytest.mark.parametrize(
    "q,i,ok",
    [
        ("old", 1, True),
        ("old", 2, False),
        ("oldtext", 1, False),
        ("new", 2, True),
        (" ", 2, False),
    ],
)
def test_exact_quote(q, i, ok):
    assert answer(q, i)["issues"][0]["exact"] is ok


@pytest.mark.parametrize("i", [0, 3, True, "1"])
def test_bad_step(i):
    assert answer(i=i) is None


def test_blind_files_and_score_schema(tmp_path):
    results = {
        k: (answer(), {"usage": {}, "events": k, "status": 0}) for k in t.design()
    }
    s.pack(tmp_path, results)
    for reader in "AB":
        folder = tmp_path / "blind" / reader
        for group in ("notes", "issues"):
            data = t.h.get(folder / f"{group}.json")
            assert len(data) == (4 if group == "notes" else 1)
            assert set(data[0]) == (
                {"text", "id"} if group == "notes" else {"id", "quote", "reason"}
            )
            text = "".join(
                row["id"] + (" WR1\n" if group == "notes" else " 30\n") for row in data
            )
            (folder / f"{group}.txt").write_text(text, encoding="utf8")
    columns, *rows = s.rows(tmp_path, results)
    assert len(rows) == 48 and len(columns) == len(set(columns))
    assert all(len(row) == len(columns) for row in rows)
    (folder / "issues.txt").write_text("001 33\n001 33\n", encoding="utf8")
    with pytest.raises(ValueError):
        list(s.rows(tmp_path, results))


@pytest.mark.parametrize(
    ("left", "right", "start", "result"),
    [
        ("WWRR", "WWRR", 1, 1),
        ("WWRR", "WWRR", 2, 2),
        ("OWRR", "OWRR", 1, 2),
        ("MWRR", "OWRR", 1, -1),
        ("RWRR", "UWRR", 1, 2),
        ("RWRR", "RURR", 1, -1),
        ("UORR", "RORR", 1, 0),
    ],
)
def test_first(left, right, start, result):
    assert s.first_error(left, right, start) == result


def score(states, *, other=None, info=None, grades=("3", "3")):
    return dict(
        zip(
            s.POSITIONS,
            s.decisions(info or answer(), states, other or states, [grades], 1),
            strict=True,
        )
    )


def test_credit_requires_every_link():
    ideal = score("WWRR")
    assert ideal["corrected"] and ideal["full"]
    assert score("OORR")["false_alert"]
    assert not score("WWRR", grades=("3", "1"))["located"]
    assert score("WWRR", grades=("3", "2"))["located"]
    for data in [
        score("OWRR"),
        score("WWRR", info=answer("changed")),
        score("WWRO"),
        score("WWRR", other="WWRM"),
        score("WWRR", grades=("3", "2")),
    ]:
        assert not data["full"]


def test_deletion_is_not_repair():
    assert not score("WWOR")["corrected"]
    assert not score("WWRR", other="WWUR")["corrected"]
    assert score("RROO")["lost"]
    assert not score("RROO", other="RRRO")["lost"]
    assert not score("RRMR")["lost"]
    assert score("RRRR")["kept"]
