"""Replay scoring, not generation, of the first synthetic declaration exercise."""

from pathlib import Path

from assertion_trial import fingerprint, packets, score

from triage.holmes_io import parse_object


def test_first_attempts_and_input_digests_are_bound_to_the_frozen_exercise():
    data = parse_object((Path(__file__).parent / "fixtures" / "assertion_votes.json").read_bytes())
    assert data["seed"] == "337869e9"
    arms, keys = packets(int(data["seed"], 16))
    assert fingerprint(arms) == data["inputs"]
    assert arms.keys() == data["first"].keys()
    votes = {}
    for group, rows in data["first"].items():
        assert rows.keys() == arms[group]["cases"].keys()
        assert all(v["content"] == "" for v in rows.values())
        assert votes.keys().isdisjoint(rows.keys())
        votes.update(rows)
    totals, _ = score(keys, votes)
    assert totals == {
        arm: {"action": 6, "target": 0, "direct": 0, "lost": 0, "missing": 6}
        for arm in ("plain", "compact", "full")
    }
    assert totals["compact"]["target"] < 4
