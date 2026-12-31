import pytest

from scripts import dispatch_mask_score as s


def fixtures():
    rows = {}
    for key, old, target in (
        ("u1T", "c", "b"),
        ("u1M", "c", "b"),
        ("q1", "d", "a"),
        ("q2", "a", "a"),
    ):
        rows[key] = {
            "case": key[:2],
            "series": "Q" if key.startswith("q") else key[-1],
            "service": old,
            "target": target,
            "lead": old,
            "interface": old,
        }
    return rows


def test_missing_and_disagreement_are_not_repairs():
    rows = fixtures()
    a = s.tally(rows, {"u1T": "b", "u1M": "a", "q1": "unknown", "q2": None})
    assert a["alerts"] == ["u1M", "u1T"]
    assert a["fix"] == ["u1T"] and a["changed_wrong"] == ["u1M"]
    assert a["unknown"] == ["q1"] and a["missing"] == ["q2"]
    assert a["after"] == 2
    assert a["random_flagged"] == [2, 1]


def test_repeat_by_different_targets_and_tickets():
    rows = fixtures()
    pair = {k: {"A": v["service"], "B": v["target"]} for k, v in rows.items()}
    good = s.measure(rows, pair)
    assert s.repeat(good)
    assert s.permit(good, True) and not s.permit(good, False)
    assert good["all"]["B"]["tickets"]["net"] == 2
    assert len(good["all"]["B"]["fix"]) == 3
    pair["q2"]["B"] = "z"
    bad = s.measure(rows, pair)
    assert s.repeat(bad) and not s.permit(bad, True)
    assert bad["all"]["B"]["random_flagged"] == [3, 1]
    pair["q1"]["B"] = "d"
    assert not s.repeat(s.measure(rows, pair))


def test_stability_requires_same_new_service():
    pair = {"u": {"A": "c", "B": "d"}}
    diff = {"u": {"A": "a", "B": "d"}}
    assert s.stable(pair, diff) == {"u": {"A": "unknown", "B": "d"}}
    with pytest.raises(ValueError):
        s.stable(pair, {})


def test_transport_errors_cannot_count_as_disagreements():
    pair = {k: {"A": v["target"], "B": None} for k, v in fixtures().items()}
    stats = s.measure(fixtures(), pair)
    assert stats["different"] == []
    assert stats["complete_pairs"]["A"]["n"] == 0
    assert len(stats["all"]["A"]["fix"]) == 3
    assert stats["unpaired"] == sorted(pair)


def test_interface_applies_to_named_inputs_only():
    rows = s.cases()
    assert all(v["interface"] == v["lead"] for v in rows.values() if v["series"] != "T")
    assert all(v["step"] == (1 if v["series"] == "Q" else 2) for v in rows.values())
    assert sum(v["service"] != v["target"] for v in rows.values()) == 9
