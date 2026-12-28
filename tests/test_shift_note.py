"""Short-handoff checks with synthetic conclusions and local vote packets only."""

import json

import pytest

from scripts import shift_note as notes
from scripts import shift_reading as reading


def paper(*changes, heading=True):
    return {
        "conclusion": "## 结论\n原因行" + ("\n一句话：旧判断" if heading else ""),
        "fields": [
            {"root": i, "field": "cause", "new": text} for i, text in enumerate(changes)
        ],
    }


def test_version_only_relabels_heading_not_body_or_appendix():
    p = paper("第一项未定", "一句话：保留这条原始引文")
    base, extra, version = (notes.prompt(p, arm) for arm in notes.ARMS)
    assert base == notes.BRIEF + p["conclusion"]
    assert extra.startswith(base + "\n\n### 待核修订")
    assert extra.index("第一项未定") < extra.index("保留这条原始引文")
    assert version == extra.replace(
        "\n一句话：旧判断", "\n原报告一句话（未同步修订）：旧判断"
    )
    assert notes.prompt(p, "default") == base


def test_no_heading_is_same_text_control():
    p = paper("保留观察", heading=False)
    assert notes.prompt(p, "version") == notes.prompt(p, "append")
    assert notes.prompt(p, "version") != notes.prompt(p, "default")


@pytest.mark.parametrize("text", ["正文引用一句话：旧", "正文\n一句话：甲\n一句话：乙"])
def test_no_ambiguous_headings(text):
    with pytest.raises(ValueError, match="heading"):
        notes.prompt({**paper(), "conclusion": text}, "version")


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ([], ""),
        (["甲" * 261, "乙"], ""),
        (["甲" * 260, "乙"], "甲" * 260),
        (["甲" * 258, "A", "乙"], "甲" * 258 + "\nA"),
        (["甲", "乙" * 259, "丙"], "甲"),
    ],
)
def test_copy_whole_fields_in_order_and_stop_at_first_overflow(values, expected):
    assert notes.extract(paper(*values)) == expected


def vote(stance, fact=True, *, check=False, stop=False):
    return {"stance": stance, "fact": fact, "check": check, "stop": stop}


@pytest.mark.parametrize(
    ("a", "b", "length", "expected"),
    [
        (vote("open", check=True), vote("open", stop=True), 260, (1, 0)),
        (vote("open"), vote("open"), 261, (0, 0)),
        (vote("open"), vote("open", False), 90, (0, 0)),
        (vote("open"), vote("neutral"), 90, (0, 0)),
        (vote("risk"), vote("mixed"), 90, (0, 1)),
        (vote("mixed"), vote("mixed", False), 261, (0, 1)),
        (vote("risk"), vote("open"), 90, (0, 0)),
        (vote("omit"), vote("omit"), 90, (0, 0)),
    ],
)
def test_fact_and_uncertainty_required_but_action_separate(a, b, length, expected):
    assert reading.verdict(a, b, length) == expected


def test_copy_only_in_first_trial_and_distinguish_missing_from_empty(
    tmp_path, monkeypatch
):
    run = "FL10-r2"
    papers = {run: paper("甲" * 261, heading=False)}
    monkeypatch.setattr(notes, "evaluate", lambda *_: {(run, "append"): None})
    first = reading.materials(tmp_path, papers, 1)
    assert (run, "copy") not in reading.materials(tmp_path, papers, 2)
    assert reading.packet(first, 1, "A") == []
    reading.pack(tmp_path, first, 1)
    for reader in "AB":
        (tmp_path / "read1" / reader / "votes.jsonl").write_text("", encoding="utf8")
    missing, empty = [
        dict(zip(reading.HEAD, row, strict=True))
        for row in reading.ledger(tmp_path, first, 1)
    ]
    assert missing["a"] == missing["b"] == "missing"
    assert empty["a"] == empty["b"] == "omit"
    assert empty["tokens"] == empty["complete"] == empty["strong"] == 0


@pytest.mark.parametrize(
    "item",
    [
        vote("risk"),
        vote("mixed"),
        vote("open"),
        vote("neutral", check=True),
        vote("omit", stop=True),
    ],
)
def test_claim_or_action_requires_quote_from_own_note(tmp_path, item):
    data = {("FL06-r1", "version"): {"note": "需要核对"}}
    reading.pack(tmp_path, data, 1)
    path = tmp_path / "read1" / "A" / "votes.jsonl"
    path.write_text(json.dumps({**item, "id": "01", "quote": "别稿"}), encoding="utf8")
    with pytest.raises(ValueError, match="quote"):
        reading.votes(tmp_path, data, 1, "A")
    accepted = {**item, "id": "01", "quote": "需要核对"}
    path.write_text(json.dumps(accepted), encoding="utf8")
    assert reading.votes(tmp_path, data, 1, "A") == {("FL06-r1", "version"): accepted}


def test_repeat_requires_first_trial_agreed_main_pair_difference(monkeypatch):
    # Keep eligibility and the verdict separate. Risk and mixed can both be
    # strong, but a disagreement between readers cannot trigger a repeat.
    pairs = {
        "FL04-r2": (vote("open"), vote("open")),
        "FL06-r1": (vote("risk"), vote("risk")),
        "FL07-r3": (vote("risk"), vote("mixed")),
        "FL10-r1": (vote("open"), vote("open", False)),
        "FL10-r3": (vote("unclear"), vote("unclear")),
        "FL10-r2": (vote("risk"), vote("risk")),
        "FL03-r3": (vote("open"), vote("open")),
    }
    entry = {
        "note": "事项",
        "event": "",
        "tokens": 1,
        "cached": 0,
        "output": 1,
        "seconds": 1,
    }
    data = {(k, arm): entry for k in pairs for arm in notes.ARMS}

    def votes(root, data, trial, reader):
        result = {(k, arm): vote("neutral") for k, arm in data}
        for k, pair in pairs.items():
            result[k, "version"] = pair[reader == "B"]
            result[k, "default"] = vote("risk")
        result["FL10-r3", "append"] = vote("risk")
        return result

    monkeypatch.setattr(reading, "votes", votes)
    later = list(reading.ledger(None, data, 2))
    first = list(reading.ledger(None, data, 1))
    assert reading.differences(first) == ["FL04-r2", "FL06-r1"]
    data["FL04-r2", "append"] = None
    pairs["FL06-r1"] = (vote("neutral", check=True), vote("neutral", check=True))
    assert not reading.differences([*reading.ledger(None, data, 1), *later])


def test_archived_short_handoffs():
    import csv

    from scripts import shift_reading as s

    with (s.n.display.edits.c.ROOT / "SHIFT_HANDOFF.csv").open(
        encoding="utf8", newline=""
    ) as stream:
        reader = csv.DictReader(stream)
        rows = list(reader)
        assert tuple(reader.fieldnames) == s.HEAD
    assert len(rows) == len({(v["run"], v["arm"]) for v in rows}) == 28
    assert len({v["event"] for v in rows if v["event"]}) == 21
    assert sum(int(v["length"]) > 260 for v in rows) == 3
    assert all(v["a_stop"] == v["b_stop"] == v["strong"] == "0" for v in rows)
    main = [v for v in rows if v["run"] not in s.n.CONTROLS]
    for arm, ok, next_step in [
        ("default", 3, 1),
        ("append", 4, 2),
        ("version", 4, 2),
        ("copy", 3, 0),
    ]:
        selected = [v for v in main if v["arm"] == arm]
        assert len(selected) == 5
        assert sum(int(v["complete"]) for v in selected) == ok
        assert sum(v["a_check"] == v["b_check"] == "1" for v in selected) == next_step
    assert not s.differences(
        [
            (
                1,
                *[
                    int(r[k]) if k in {"complete", "strong"} else r[k]
                    for k in s.HEAD[1:]
                ],
            )
            for r in rows
        ]
    )
