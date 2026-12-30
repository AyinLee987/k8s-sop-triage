import pytest

from scripts import mixed_exclusion as m

NAMES = ["frontend", "cartservice"]
BASE = {
    "notes": [],
    "choice": "frontend",
    "gap": "a gap",
    "request": "check a timestamp",
}


def test_constancy():
    rows = m.selection()
    assert len(rows) == 15
    assert {rows[s]["index"] for s in m.prev.u.TARGETS} == {6}
    jobs, names = m.design(rows)
    assert len(jobs) == 60
    for s, arm, rep in jobs.values():
        assert set(rows[s]["A"]) == set(names[s])
        assert m.order(names[s], rep) == m.order(names[s], 3 - rep)[::-1]
        assert [s, "each" if arm == "direct" else "direct", rep] in jobs.values()
    assert len(m.shuffle(jobs)) == len(jobs)


def test_only_note_instruction_changes():
    body = "the same text"
    a, b = (m.prompt(body, [4, 8], NAMES, k).replace(m.STEP[k], "") for k in m.STEP)
    assert a == b and "same" in a


def test_notes_and_choice_independent():
    assert m.inspect(BASE, "direct", NAMES)["complete"]
    assert not m.inspect(BASE, "each", NAMES)["complete"]
    notes = [{"service": k, "scope": "partial"} for k in NAMES]
    full = m.inspect(dict(BASE, notes=notes), "each", NAMES)
    assert full["complete"] and full["before"]
    assert full["hash"] == m.inspect(BASE, "direct", NAMES)["hash"]
    assert not m.inspect(dict(BASE, notes=notes[::-1]), "each", NAMES)["complete"]
    assert not m.inspect(dict(BASE, notes=notes), "direct", NAMES)["complete"]


@pytest.mark.parametrize(
    "change",
    [{"choice": "emailservice"}, {"choice": ""}, {"request": " "}, {"gap": None}],
)
def test_unknown_service_or_partial_application(change):
    with pytest.raises(ValueError):
        m.inspect({**BASE, **change}, "each", NAMES)


def test_no_request():
    v = m.inspect(dict(BASE, choice="", request="", gap=""), "direct", NAMES)
    assert v["choice"] == ""
