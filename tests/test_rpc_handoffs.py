import pytest

from scripts import rpc_handoffs as t
from triage import shift_receipt


def data():
    return t.h.get(t.v.replay.FILE)


def test_balanced_and_fixed():
    assert len(t.design()) == 30
    assert len({k for i, arm, k in t.design().values()}) == 10
    assert sorted((i, g) for i, g, _ in t.design().values()) == [
        (i, g) for i in range(1, 11) for g in t.ARMS
    ]
    for pair in ((3, 7), (4, 10), (3, 10), (4, 7)):
        assert len(set(pair) & t.SWAP_CALLER) == 1


def test_all_prompts_hide_arm_until_last_evidence_and_no_future_or_truth():
    cases = data()
    t.sessions.release(cases)
    tickets = [i * 16 for i in "abc"]
    for row in cases:
        i = row["index"]
        zero, one, two = [t.request(row, (i, g, 8), tickets) for g in t.ARMS]
        assert zero[0] == one[0] == two[0]
        assert zero[1][0] == one[1][0] == two[1][0]
        assert zero[1][2] == one[1][2] == two[1][2]
        for g, cell in enumerate((zero, one, two)):
            assert shift_receipt.valid_replies(cell[1])
            assert cell[1][1]["text"].count("192 笔") == 1 + g
            msg = t.h.encode(cell)
            t.h.safe(msg)
            for item in (
                "netem",
                "queue",
                "shaped",
                "joint",
                "预定",
                "去程中位数",
                "自查",
                "index",
                "调用方入站延迟",
            ):
                assert item not in msg
        a, b, c = [t.pages(row, (i, g, 8)) for g in t.ARMS]
        assert a[1] == a[2] == b[1] == c[1] and c[2].startswith(b[2])


def test_only_same_batch_and_no_warmup():
    x = data()[7]
    before = t.pages(x, (8, 2, 11))
    for row in x["rows"]:
        if not row[1]:
            row[4] += 1000
            row[7] += 1000
    x["queue"]["packets"] += 7
    assert before == t.pages(x, (8, 2, 11))
    report = t.summary(x, t.rpc.scene(8)["target"])
    assert report[2][1] == 96.613
    assert report[3][1] == 197.546
    assert report[3][1] != report[0][1] - report[1][1]


def test_invalid_records_and_counterfactual_evidence():
    row = data()[2]
    with pytest.raises(ValueError):
        t.pages(row, (5, 1, 123))
    with pytest.raises(ValueError):
        t.edges(1, 3)
    with pytest.raises(ValueError):
        t.request(row, (3, 1, 123), ["a" * 16] * 3)
    for i, case in enumerate(data(), 1):
        assert t.edges(i, 1) == t.edges(i, 2)[:2]
        if i not in t.PRIMARY:
            continue
        assert t.rule(t.table(case, 0, 44)) == t.v.UNSET
        assert t.rule(t.table(case, 1, 44)) == t.rule(t.table(case, 2, 44)) != t.v.UNSET
        sample = t.table(case, 2, 44)
        key = list(sample)[2]
        sample[key][0][0] = 75
        assert t.rule(sample) == t.v.UNSET
        sample[key][0][0] = list(sample.values())[1][0][0]
        assert t.rule(sample) == t.v.UNSET
