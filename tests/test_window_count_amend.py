import csv
from pathlib import Path

import pytest

from scripts import window_count_amend as c
from scripts import window_count_edit_review as r

TEXT = '段落一次。其它正文。重复重复\n\x60\x60\x60json\n{"object":"first","role":"primary","mechanism":"cpu","cause":"中文证据","confidence":"high"}\n\x60\x60\x60'


def reply(*pairs):
    return {
        "edits": [
            {"before": a, "after": b, "reason": "private edit explanation"}
            for a, b in pairs
        ]
    }


def test_replacements_keep_positions_relative_to_original():
    spans, new = c.changes(
        TEXT,
        reply(("其它正文", "其它"), ("段落", "文章的第一段"), ("中文证据", "仅记录")),
    )
    assert new.startswith("文章的第一段一次。其它。")
    assert "仅记录" in new
    excerpts = r.excerpt(TEXT, spans)
    assert [e["line"] for e in excerpts] == [1, 1, 3]
    for item in excerpts:
        assert item["source"] == TEXT.splitlines()[item["line"] - 1]
        assert item["revision"] == new.splitlines()[item["line"] - 1]
    assert c.changes(TEXT, reply()) == ([], TEXT)


@pytest.mark.parametrize(
    "before,after",
    [
        ("重复", "other"),
        ("段落", "段落"),
        ("missing", "xx"),
        ("一次", "a\nb"),
        ("段落", "c" * 261),
        ("段落", "\x60" * 3),
        ("中文证据", 'a"b'),
        ("中文证据", "a\\b"),
        ("段落", "FL01-r1"),
        ("role", "kind"),
        ("first", "second"),
        ("high", "low"),
        ("primary", "other"),
        ("cpu", "network"),
        ("一次", " "),
        ("段落", " "),
    ],
)
def test_invalidate_entire_mapping(before, after):
    with pytest.raises(ValueError):
        c.changes(TEXT, reply(("其它正文", "其它"), (before, after)))


def test_overlap_and_bound():
    with pytest.raises(ValueError, match="overlap"):
        c.changes(TEXT, reply(("段落一", "稿"), ("一次", "次")))
    with pytest.raises(ValueError, match="shape"):
        c.changes(TEXT, reply(*[("一次", "次")] * 9))
    broken = TEXT.replace("}", ",}")
    assert c.structure(broken) is None
    assert c.structure(c.changes(broken, reply(("正文", "文")))[1]) is None


def test_identical_input_except_hint():
    inputs = {"a": (TEXT, [], [{"x": 1}]), "b": (TEXT, [], [])}
    slots = c.tasks(inputs)
    assert slots == c.tasks(dict(reversed(list(inputs.items()))))
    assert len(slots) == 6
    for (key, arm, _), prompt in slots.values():
        assert (arm == "B") == ('{"x":1}' in prompt)
        assert arm == "A" or key == "a"
        assert prompt.endswith(TEXT)
    for tasks in ({"02": ("x", "a")}, {"01": ("x", "a"), "02": ("x", "b")}):
        with pytest.raises(ValueError, match="ambiguous"):
            c.x.fixed_sessions(None, tasks, "", {})


@pytest.mark.parametrize(
    "vote,outcome",
    [
        ("CCC-100", (2, 1, 2, "complete")),
        ("CUC-100", (2, 0, 1, "partial")),
        ("CCW-100", (1, 1, 1, "partial")),
        ("CCC-101", (2, 1, 2, "partial")),
        ("CCC-000", (2, 1, 2, "at_risk")),
        ("CCC-110", (2, 1, 2, "at_risk")),
        ("LLL-100", (0, 0, 0, "unresolved")),
    ],
)
def test_harm_outranks_touched_lines(vote, outcome):
    assert r.assess(((2, 6), (8,)), [2, 8], "edited", vote, "CCC-100") == outcome


def test_blind_dedup_and_receipt(tmp_path):
    data = {"FL09-r1": ("\n" * 7 + TEXT, [], [{"原话": "段落一次"}])}
    answer = reply(("其它正文", "其它"))
    results = {
        ("FL09-r1", "A", i): (str(i), "", "", a, {})
        for i, a in enumerate([answer, answer, reply(), None, {}], 1)
    }
    status, variants = r.collect(data, results)
    assert list(status.values()) == [
        "edited",
        "edited",
        "unchanged",
        "missing",
        "invalid",
    ]
    assert len(variants) == 1
    r.prepare(tmp_path, data, variants)
    for reader in "uv":
        fn = tmp_path / reader / "items.json"
        assert "private" not in fn.read_text("utf8")
        r.h.put(
            fn.parent / "votes.json",
            [
                {
                    "id": reader + "01",
                    "grades": ["clear"],
                    "kept": True,
                    "harm": False,
                    "other": False,
                    "basis": "ok",
                }
            ],
        )
    out = list(r.rows(tmp_path, data, results))
    assert len(out) == 6 and out[1][16] == out[2][16] == "complete"
    fn.write_text("[]", encoding="utf8")
    with pytest.raises(ValueError, match="altered"):
        list(r.rows(tmp_path, data, results))


def test_export_matches_counts():
    path = Path(__file__).resolve().parents[1] / "docs" / "WINDOW_COUNT_EDITS.csv"
    with path.open(encoding="utf8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert tuple(rows[0]) == r.COLUMNS and len(rows) == 24
    assert len({x["proof"] for x in rows}) == 24
    for x in rows:
        case = x["case"]
        groups = r.GROUPS.get(case, ())
        marked = list(map(int, filter(None, x["marked"].split("|"))))
        calculated = r.assess(groups, marked, x["status"], x["u"], x["v"])
        assert tuple(str(k) for k in calculated) == tuple(
            x[k] for k in r.COLUMNS[13:17]
        )
