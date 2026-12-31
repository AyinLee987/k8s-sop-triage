import pytest

from scripts import skip_review as s


@pytest.mark.parametrize(
    ("kind", "signal", "expected"),
    [
        ("network", None, ["U", "C"]),
        ("app", "app", ["U"]),
        ("network", "app", ["U", "B", "C"]),
        ("unknown", "network", ["U", "A", "B", "C"]),
        ("config", "app", ["U", "C"]),
    ],
)
def test_explicit_confirmed_and_contrary(kind, signal, expected):
    name = "frontend"
    v = s.decide(
        [[[name], "primary", kind]], [name], (name, signal) if signal else None
    )
    assert [k for k, vote in v["send"].items() if vote] == ["full", *expected]


def test_ambiguous_topics_cannot_be_matched():
    old = [[["frontend"], "primary", "network"]]
    for rows, targets in [
        (old, []),
        (old, ["frontend", "cartservice"]),
        (old * 2, ["frontend"]),
    ]:
        assert not s.decide(rows, targets, None)["send"]["U"]
    with pytest.raises(ValueError):
        s.decide(old, ["frontend"], ("cartservice", "network"))


def test_unavailable_not_a_saving():
    rows = s.verified()
    assert len(rows) == 19
    assert not any(rows["318-H01"]["send"].values())
    for key in rows:
        assert set(rows[key]["send"]) == set(s.ARMS)
    assert [sum(v["send"][a] for v in rows.values()) for a in s.ARMS] == [
        18,
        12,
        2,
        3,
        10,
    ]
