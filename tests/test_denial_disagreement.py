from fractions import Fraction

from scripts import denial_disagreement as d


def test_merge_only_on_real_shared_word():
    a = ["cartservice", 10, 21, True]
    b = ["adservice", 22, 31, True]
    x = {
        "paper": "f",
        "read": 1,
        "loc": [0, 32],
        "pick": "cartservice",
        "mentions": [a, b],
    }
    y = {"paper": "f", "read": 2, "loc": [18, 32], "pick": "adservice", "mentions": [b]}
    pair = d.choices([x, y], "different")
    assert pair[0]["extras"] == [b] and not pair[1]["extras"]
    assert not d.choices([x, {**y, "pick": "cartservice"}], "different")[0]["extras"]
    assert not d.choices([x, {**y, "paper": "z"}], "different")[0]["extras"]
    assert not d.match(pair[0], "adservice", [[23, 35]])
    assert d.match(pair[0], "adservice", [[22, 35]])


def test_reference_overlap_and_rebuttal():
    v = ["redis-cart", "whole", [11, 22], None]
    pair = [[v], [["redis-cart", "whole", [1, 18], None]]]
    assert d.references(pair)["redis-cart"] == ("reference", [[11, 18]])
    pair[0].append(["redis-cart", "whole", [1, 9], [23, 31]])
    assert d.references(pair)["redis-cart"] == ("counter", [])
    assert d.references([None, [v]])["redis-cart"] == ("split", [])


def test_same_cost_random_coverage():
    assert d.lottery(0, 0, 0) == 0
    assert d.lottery(3, 2, 2) == 1
    assert d.lottery(4, 2, 2) == Fraction(5, 6)


def test_known_recovery_fails_transfer_gate():
    doc = d.verified()
    assert not doc["keep"]
    models = doc["methods"]
    assert [models[m]["pairs"] for m in d.METHODS] == [70, 70, 82, 141, 159]
    assert [models[m]["comparison"]["counts"]["covered"] for m in d.METHODS] == [
        34,
        34,
        37,
        60,
        76,
    ]
    arm = models["different"]
    assert arm["regression"] == models["literal"]["regression"]
    assert arm["comparison"]["expected"] == [2, 1]
    assert arm["comparison"]["counts"]["gains"] == 1
    assert arm["details"]["FV07-r2"]["new"] == [
        "adservice",
        "recommendationservice",
        "redis-cart",
    ]
    assert arm["details"]["FV02-r3"]["added"] == {
        "adservice": "elsewhere",
        "redis-cart": "elsewhere",
    }
