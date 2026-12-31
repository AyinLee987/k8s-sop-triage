from scripts import upstream_result as u


def test_unmapped_grades_cannot_supply_a_service(monkeypatch):
    monkeypatch.setattr(
        u.scan.targets, "answer", lambda *args: {"correct": {"frontend"}}
    )
    r = u.simplify(
        "x",
        {
            "pass": False,
            "extra": [
                {"kind": "被拖累的上游", "object": "cartservice-pod in private place"},
                {"kind": "不存在的问题", "object": "paymentservice"},
            ],
        },
    )
    assert r["correct"] == ["frontend"]
    assert [e["service"] for e in r["extras"]] == [None, "paymentservice"]
    assert "private" not in str(r)


def test_counts_do_not_repeat_service_mentions():
    d = {
        "channels": {
            "log": {"A": [1, 2]},
            "body": {"A": [1, 3], "B": [3]},
            "alias": {"C": [2]},
        },
        "spoken": [1, 2, 3],
        "todos": [2],
    }
    w = u.opportunity({"f": d})
    assert w["all"] == {"speech": 3, "speakers": 1, "plans": 1, "named": 1, "logs": 1}
    assert w["from_three"] == {
        "speech": 1,
        "speakers": 1,
        "plans": 0,
        "named": 1,
        "logs": 0,
    }


def test_published_verdict_replays_without_private_files():
    obj = u.verified()
    assert obj["reports"]["n"] == 42
    assert obj["reports"]["cases"] == 14
    assert obj["advance"] == (obj["main"]["text"]["cases"] >= 2)
