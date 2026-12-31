from scripts import dispatch_line_result as r


def test_separate_wrong_missing_invalid():
    truth = {"cart": "network", "front": "cpu"}
    cart = {"cart": ["dispatch", "network", 10]}
    other = {"logs": ["dispatch", "app", 10]}
    both = {**cart, "front": ["dispatch", "cpu", 11]}
    assert r.compare(None, truth) == "invalid"
    assert r.compare({}, truth) == "none"
    assert r.compare(cart, truth) == "partial"
    assert r.compare(both, truth) == "complete"
    assert r.compare({**both, **other}, truth) == "wrong"
    assert r.compare({**both, "front": ["dispatch", "app", 11]}, truth) == "wrong"
    assert r.compare({**both, "logs": ["watch", "app", 10]}, truth) == "complete"


def test_observed_targets_and_cuts():
    good = {"front": ["dispatch", "cpu", 1]}
    uncertain = {"front": ["watch", "cpu", 1]}
    readings = {
        "E": {"S": [good, good], "A": [None, {}]},
        "L": {"S": [good, uncertain], "A": [good, good]},
    }
    data = r.coverage({"T": readings}, {"T": {"front": "cpu"}})
    assert data["S"]["lost"] == ["T"]
    assert data["A"]["gained"] == ["T"]
    assert data["S"]["L"]["targets"] == {"right": 1, "watch": 1}
    assert data["A"]["E"]["targets"] == {"unlisted": 1}
    assert data["A"]["E"]["reads"] == {"none": 1, "invalid": 1}


def test_measured_usage_not_all_attempts():
    events = [
        {"issue": "", "usage": [200, 5, 70], "seconds": 2.0},
        {"issue": "exit", "usage": None, "seconds": 1.5},
    ]
    assert r.cost(events) == {
        "reads": 2,
        "measured": 1,
        "issues": {"exit": 1},
        "seconds": 3.5,
        "input": 200,
        "output": 5,
        "cached": 70,
    }
