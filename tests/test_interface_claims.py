import pytest

from scripts import interface_claims as m


def verdict(**changes):
    return {
        "id": "101",
        "label": "E",
        "quote": "网卡未丢包",
        "action": "排除网络",
        "why": "test",
        "support": "mixed",
        **changes,
    }


BODY = "网卡未丢包，所以排除网络。"


def test_positions_are_characters():
    label, support, i, n, j, k = m.locate(BODY, verdict())
    assert (label, support, i) == ("E", "mixed", 0)
    assert BODY[i : i + n] == "网卡未丢包"
    assert BODY[j : j + k] == "排除网络"
    assert m.locate(BODY, verdict(label="C", support="none", action=""))[4:] == (-1, 0)


@pytest.mark.parametrize(
    "changes",
    [
        {"label": "EX"},
        {"quote": ""},
        {"action": "未出现"},
        {"support": "none"},
        {"label": "C"},
        {"label": "N", "support": "none", "action": ""},
        {"label": 0},
        {"quote": "网络", "action": "  "},
    ],
)
def test_unsupported_level_or_passage(changes):
    with pytest.raises(ValueError):
        m.locate(BODY, verdict(**changes))


def test_nonunique_citation():
    with pytest.raises(ValueError):
        m.locate(BODY + BODY, verdict())
    with pytest.raises(ValueError):
        m.anchor("零零零", "零零", True)


def test_blind_mapping_is_stable():
    samples = {("a", i, False): str(i) * i for i in range(1, 42)}
    a = m.assignment(samples, "A")
    assert a == m.assignment(dict(reversed(samples.items())), "A")
    assert a != m.assignment(samples, "B")
    assert set(a.values()) == samples.keys()
    assert {k[0] for k in a} == set("12345")


def test_structured_path_uses_original_tagger():
    import json

    final = ("demo", 0, True)
    claim = {"object": "frontend", "cause": "网卡无丢包"}
    raw = json.dumps({"root_causes": [claim]}, ensure_ascii=False)
    assert m.structured(final, raw) == "hit"
    assert m.structured(final, raw.replace("无丢包", "收发正常")) == "miss"
    assert m.structured(("demo", 1, False), raw) == "intermediate"
    assert m.structured(final, "无丢包") == "unstructured"
    assert m.TERM.search("无丢包，仍不能排除网络")


def test_public_passages_and_counts():
    import csv
    from collections import Counter

    with m.OUTPUT.open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        assert tuple(reader.fieldnames) == m.FIELDS
    assert len({(r["run"], r["turn"]) for r in rows}) == len(rows) == 96
    assert Counter(r["a_label"] + r["b_label"] for r in rows) == {
        "NN": 56,
        "CC": 22,
        "OO": 10,
        "EE": 7,
        "OE": 1,
    }

    def aligned(r, offset, length):
        a, b = [int(r[s + "_" + offset]) for s in "ab"]
        x, y = [int(r[s + "_" + length]) for s in "ab"]
        return 0 <= min(a, b) and max(a, b) < min(a + x, b + y)

    both = [r for r in rows if r["a_label"] == r["b_label"] == "E"]
    assert all(
        r["terminal"] == "1"
        and int(r["turn"]) > 0
        and r["a_support"] == r["b_support"] == "mixed"
        and aligned(r, "start", "size")
        and aligned(r, "decision", "length")
        for r in both
    )
    assert len({r["run"].split("-")[0] for r in both}) == 4
    assert [
        (
            sum(int(r["term"]) for r in group),
            sum(r["structured"] == "hit" for r in group),
        )
        for group in (rows, both)
    ] == [(16, 10), (6, 4)]
