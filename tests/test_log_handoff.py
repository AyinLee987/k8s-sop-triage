"""The same primary evidence and action budget must be available under every display policy."""

from collections import Counter
from dataclasses import replace

import pytest

from experiments.log_sample import handoff as h

SEAL = "70ca0e031ec38ae9fb4c5b5e5be010c5001a3bd000eb3d0532b0206875da2e11"


def test_paired_displays_and_balanced_panels(tmp_path, monkeypatch):
    collection = h.panels()
    report = h.audit(collection)
    assert report["seal"] == SEAL and report["max_recoveries_per_text"] == {
        "original": 12,
        "wording": 18,
        "counts": 21,
    }
    assert sum(t["recoverable"] for t in report["groups"].values()) == 24
    assert sum(t["edited"] for t in report["groups"].values()) == 24
    all_rows = [r for batch in collection.values() for r in batch]
    assert len(all_rows) == len({r["id"] for r in all_rows}) == 99
    assert Counter((r["ticket"].name, r["arm"]) for r in all_rows) == Counter(
        (t.name, arm) for t in h.tickets() for arm in h.ARMS
    )
    for batch in collection.values():
        trials = [r["ticket"] for r in batch]
        assert len({t.name.split("-")[0] for t in trials if t.name.startswith("t")}) == 8
        assert Counter(key for t in trials for key in h.reachable(t)) == {"A": 4, "B": 4}
        assert len({row["arm"] for row in batch}) == 1
        assert len(trials) == 11
    out = tmp_path / "blind"
    h.export(collection, out)
    with pytest.raises(FileExistsError):
        h.export(collection, out)
    assert len(list(out.glob("*.txt"))) == 9
    assert (out / "commitment.sha256").read_text().strip() == SEAL
    monkeypatch.setattr(h, "SECOND", "other")
    assert h.seal(collection) != SEAL


def test_only_the_info_in_the_handoff_can_separate_twins():
    by_id = {t.name: t for t in h.tickets()}
    for i in range(12):
        first, second = (by_id[f"t{i}-{s}"] for s in range(2))
        assert first.panel != second.panel
        assert h.reachable(first) == ("A",) and h.reachable(second) == ("B",)
        for arm in h.ARMS:
            distinct = h.opening(first, arm) != h.opening(second, arm)
            assert distinct == (i < 6 and arm == "wording" or i < 9 and arm == "counts")


def test_hidden_content_is_never_passed_to_the_drafter_or_first_reader():
    for trial in h.tickets():
        changed = replace(
            trial,
            sides=tuple(
                replace(s, expired=not s.expired, rows=(h.Line("INFO", "hidden"),) * len(s.more) + s.page)
                for s in trial.sides
            ),
        )
        assert h._record(trial) == h._record(changed)
        assert h.edits(trial) == h.edits(changed)
        for arm in h.ARMS:
            assert h.opening(trial, arm) == h.opening(changed, arm)
        for index, row in enumerate(trial.sides):
            assert h.counts(trial)[index] == f"。已展示 2/{len(row.rows)} 行"


def test_derive_reference_independently_from_the_text_of_each_possible_response():
    observed = Counter()
    for ticket in h.tickets():
        for action in h.ACTIONS:
            lines = h.evidence(ticket, action).splitlines()
            assert len(lines) == 2
            answers = []
            for item in lines:
                header, entries = item.split("。")
                size = int(header.split(" 共 ")[1].split(" ")[0])
                lines_seen = entries.split(" | ")
                confirmed = [s.split()[0] for s in lines_seen if s.split()[1] == "ERROR"]
                answers.append(confirmed[0] if confirmed else "N" if len(lines_seen) == size else "U")
                assert len(lines_seen) <= size
            assert h.reference(ticket, action) == answers
            observed.update(x[0] for x in answers)
    assert observed["R"] == 24 and observed["P"] == 9 and observed["U"] > 0
    with pytest.raises(ValueError):
        h.reference(ticket, "AB")
