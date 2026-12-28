import json

import pytest

from scripts import checkout_retractions as r


@pytest.mark.parametrize(
    ("state", "answer"),
    [
        ("XAXF", 1),
        ("FXFF", 2),
        ("-XHH", 2),
        ("AXHH", -1),
        ("?XHH", -1),
        ("FNXX", 0),
        ("HHNF", 0),
    ],
)
def test_do_not_move_first_back_or_use_reviews(state, answer):
    assert r.earliest(state) == answer


@pytest.mark.parametrize(
    ("codes", "answer"),
    [
        ("FF11", "kept"),
        ("FH11", "kept"),
        ("AF11", "unclear"),
        ("FX11", "unclear"),
        ("NN00", "omitted"),
        ("HH00", "no_fact"),
        ("HF10", "unclear"),
        ("XX11", "over"),
    ],
)
def test_retention_requires_observation_not_only_caution(codes, answer):
    assert r.revision(*codes) == answer


def test_votes_are_linked_to_their_passage_and_restored_in_order(tmp_path):
    answer = {"versions": ["AB", "BC", "CD", "CD"]}
    results = {"x": (answer, {})}
    folder = tmp_path / "quotes121" / "a"
    folder.mkdir(parents=True)
    texts = []
    votes = []
    for n, (text, _) in r.deck(results, "a").items():
        texts.append(json.dumps({"id": n, "text": text}))
        votes.append(
            json.dumps(
                {
                    "id": n,
                    "states": "FNX",
                    "facts": "101",
                    "link": False,
                    "quotes": [text[0], "", text],
                }
            )
        )
    (folder / "texts.jsonl").write_text("\n".join(texts), encoding="utf8")
    path = folder / "votes.jsonl"
    path.write_text("\n".join(votes[::-1]), encoding="utf8")
    restored = r.read(tmp_path, results, "a")
    assert [restored["x", i]["quotes"][-1] for i in range(1, 5)] == answer["versions"]
    for bad in (votes[:-1], votes + [votes[0]], [v.replace("AB", "ZZ") for v in votes]):
        path.write_text("\n".join(bad), encoding="utf8")
        with pytest.raises(ValueError):
            r.read(tmp_path, results, "a")


@pytest.mark.parametrize(
    "change",
    [
        {"states": "NQX"},
        {"facts": "1101"},
        {"link": 1},
        {"quotes": ["A", "AB", "AC"]},
        {"quotes": ["", "AB", ""]},
        {"quotes": ["AB"]},
    ],
)
def test_unbound_or_invalid_vote(change):
    vote = {
        "id": "19",
        "states": "HFN",
        "facts": "010",
        "link": True,
        "quotes": ["A", "AB", ""],
    }
    r.validate(vote, "ABC")
    with pytest.raises(ValueError):
        r.validate({**vote, **change}, "ABC")


def test_replayed_statuses_and_two_positive_examples_in_one_case():
    import csv

    path = r.BEFORE.with_name("CHECKOUT_RETRACTIONS.csv")
    with path.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 72
    assert {(x["session"], x["topic"]) for x in rows} == {
        (k, t) for k in r.m.design() for t in r.TOPICS
    }
    for row in rows:
        assert r.earliest(row["state"]) == int(row["first"])
        assert (
            r.revision(
                row["a"][-1], row["b"][-1], row["facts_a"][-1], row["facts_b"][-1]
            )
            == row["final"]
        )
    actual = [
        (x["session"], x["topic"], x["first"]) for x in rows if x["retained"] == "1"
    ]
    assert actual == [("02", "quote", "2"), ("18", "interval", "1")]
    assert sum(x["reported"] != "0" for x in rows) == 4
    assert sum(x["topic"] == "shipping" and x["first"] == "-1" for x in rows) == 6
    assert not any(x["final"] == "over" for x in rows)
