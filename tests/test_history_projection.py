from scripts import history_projection as proj


def test_losing_truth_is_counted_on_already_failing_report():
    grades = {"01": ["FL01", "sol", False, 0, False]}
    out = proj.project(grades, {("01", 2): ("0", "keep")}, {("01", 2)})
    assert out["blocked"] == {"01": ["diagnosis", "truth"]}
    assert out["loss"] == []
    assert out["truth"] == 1


def test_unmapped_extras_and_unknowns_never_create_pass():
    grades = {"01": ["FL01", "sol", True, 2, False]}
    labels = {("01", 2): ("1", "history"), ("01", 3): ("?", "wait")}
    out = proj.project(grades, labels, set(labels))
    assert out["gain"] == []
    assert out["blocked"] == {"01": ["remaining", "unknown"]}


def test_mechanical_move_does_not_consult_event_label():
    rows = proj.h.get(proj.review.ROOT / "HISTORY_FIRST.json")
    items = set(proj.load(proj.review.ROOT)[0])
    original = proj.choices(rows, items)
    for r in rows.values():
        for ev in r["alerts"]:
            ev[-1] = "other"
    assert proj.choices(rows, items) == original
    for r in rows.values():
        for ev in r["alerts"]:
            ev[2] = None
    assert proj.choices(rows, items)["both1"] == set()


def test_history_projection_and_risk_of_blanket_deletion():
    outcomes = proj.read()
    assert outcomes["base"]["after"] == {"sol": 5, "astra": 15}
    assert outcomes["literal"]["gain"] == ["12"]
    for arm in ("list1", "list2", "list_twice", "both1", "both2", "both_twice"):
        v = outcomes[arm]
        assert v["after"] == {"sol": 7, "astra": 16}
        assert v["gain"] == ["12", "13", "34"]
        assert not v["loss"] and v["truth"] == v["unknown"] == 0
        assert v["scenes"] == ["FV01", "FV08"]
    assert outcomes["list_twice"]["extra"] == 7
    assert outcomes["both_twice"]["extra"] == 8
    assert outcomes["all"]["loss"] == ["27", "36"]
    assert outcomes["all"]["truth"] == 6
    assert outcomes["all"]["unknown"] == 2
    assert outcomes["all"]["wait"] == 5
