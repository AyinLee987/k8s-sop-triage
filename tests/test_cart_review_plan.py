from scripts import cart_review_plan as p


def test_hidden_wait_never_affects_decisions():
    masked = {
        "window": 1,
        "seq": 1,
        "GET": [
            [0, "GET", 0, 700 * p.MS],
            [1, "GetCart", 0, 50 * p.MS],
            [1, "ListRecommendations", 70 * p.MS, 699 * p.MS],
        ],
    }
    selection = p.freeze([masked])
    masked["GET"][1] = [787, "GetCart", -(10**9), 10**10]
    assert p.freeze([masked]) == selection
    masked["GET"][2][0] = 2
    assert p.visible(masked) is None


def test_missing_input_and_equality():
    row = {"window": 1, "seq": 1}
    assert all(p.freeze([row])[0]["open"]["100"].values())
    row["GET"] = [
        [0, "GET", 0, 120 * p.MS],
        [1, "ListRecommendations", 25 * p.MS, 90 * p.MS],
    ]
    decisions = p.freeze([row])[0]["open"]
    assert decisions["25"] == {"P": True, "U": True}
    assert decisions["50"] == {"P": False, "U": True}


def test_archived_decisions_use_only_available_fields():
    for x in p.verified()["rows"]:
        if x["fields"] is None:
            assert all(all(d.values()) for d in x["open"].values())
        else:
            assert x["bounds"]["P"] <= x["bounds"]["U"]
