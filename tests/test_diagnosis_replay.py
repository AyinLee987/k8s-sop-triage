"""Synthetic answer strings only. The FL reader is replaced in every CLI test."""

import json

import pytest

from scripts import diagnosis_replay as replay

FENCE = chr(96) * 3


def complete(*items):
    value = {
        "root_causes": [],
        "not_causes": [],
        "unexplained": list(items),
        "explanation": '原始"关键内容"保留',
    }
    return (
        "🧪 前文\r\n"
        + FENCE
        + "JSON\r\n"
        + json.dumps(value, ensure_ascii=False, indent=2)
        + "\r\n"
        + FENCE
    )


def test_original_incomplete_answers_are_not_repair_targets():
    valid = complete()
    broken = next(v for k, v in replay._variants(valid) if k == "close_before_last")
    report = replay.replay([valid, broken, valid + "\n撤回"])
    assert report["originals"] == {
        "total": 3,
        "complete": 1,
        "incomplete": 2,
        "statuses": {"complete": 1, "malformed": 1, "nonfinal": 1},
        "existing_drafts": 1,
    }
    cases = report["cases"]
    assert cases["close_before_last"]["restored"] == 1
    assert cases["close_before_other"]["abstained"] == 2
    assert cases["quote_pair"]["trials"] == 1
    assert cases["withdrawn_damage"]["abstained"] == 2
    for name in ("unchanged", "duplicate_key", "withdrawn", "truncated"):
        assert cases[name]["abstained"] == cases[name]["trials"] == 1
    assert cases["list_add"]["trials"] == 0
    for row in cases.values():
        assert row["trials"] == row["restored"] + row["abstained"] + row["misrepaired"]


def test_quote_pairs_stay_within_one_value_and_preserve_unusual_context():
    value = {'"key"': ['one"', '"two', "slash\\", 'escaped\\"first" then "a,b"']}
    raw = json.dumps(value)
    prefix = '  unrelated \\"other\\" \n' + FENCE + "json\n"
    text = prefix + raw + "\n" + FENCE
    changed = [v for k, v in replay._variants(text) if k == "quote_pair"]
    assert changed == [text.replace('\\"first\\"', '"first"'), text.replace('\\"a,b\\"', '"a,b"')]
    cases = replay.replay([text, raw])["cases"]
    assert cases["quote_pair"]["applicable"] == 2
    assert cases["quote_pair"]["trials"] == cases["quote_pair"]["abstained"] == 4


def test_list_boundary_swaps_cover_real_string_neighbours_only():
    value = {"a": ["甲", "乙", 4, "丙", ["丁", "戊"]], "b": "末尾"}
    text = json.dumps(value, ensure_ascii=False, indent=2)
    for kind, word in {
        "list_add": "外加",
        "list_more": "除此之外还有",
        "list_or": "或者",
        "list_and": "和",
    }.items():
        first, second = (v for k, v in replay._variants(text) if k == kind)
        assert f'"甲"{word}"乙"' in first and word not in second[: second.index("丁")]
        assert f'"丁"{word}"戊"' in second and first.count(word) == second.count(word) == 1


def test_parseable_but_merged_list_is_a_misrepair_even_with_same_keys(monkeypatch):
    def unsafe(text):
        if "外加" not in text:
            return None
        i = text.index("外加")
        changes = [{"offset": at, "old": '"', "new": '\\"'} for at in (i - 1, i + 2)]
        return {"changes": changes}

    monkeypatch.setattr(replay.diagnosis_draft, "suggest", unsafe)
    result = replay.replay([complete("入口快", "出口慢", "结账慢"), complete()])
    row = result["cases"]["list_add"]
    assert row["misrepaired"] == row["trials"] == 2
    assert row["misrepaired_answers"] == row["applicable"] == 1
    assert row["restored"] == 0


def test_full_text_including_prefix_and_formatting_is_the_oracle():
    original = complete()
    parsed, _ = replay.holmes_io.diagnosis_block(original)
    changed = original.replace("前文", "其他")
    assert replay._score(original, parsed, changed, {"changes": []}) == "misrepaired"
    assert replay._score(original, parsed, original, {"changes": []}) == "misrepaired"
    item = {"old": "其他", "new": "前文", "offset": changed.index("其他")}
    assert replay._score(original, parsed, changed, {"changes": [item]}) == "restored"
    assert replay._score(original, {}, changed, {"changes": [item]}) == "misrepaired"


def test_fixed_source_and_exclusive_counts_only_output(tmp_path, monkeypatch, capsys):
    src = tmp_path / "private.json"
    answer = complete("PRIVATE-ROW", "unpublished")
    src.write_text(json.dumps({"result": answer, "private": "sensitive"}), encoding="utf8")

    def sources(folder):
        assert folder == replay.trajectory_cost.DEFAULT
        return [src]

    monkeypatch.setattr(replay.trajectory_cost, "sources", sources)
    assert replay.main([]) == 0
    printed = capsys.readouterr().out
    assert json.loads(printed) == replay.replay([answer])
    assert all(s not in printed for s in ("PRIVATE", "private", "sensitive", "unpublished", "changes"))
    path = tmp_path / "counts.json"
    assert replay.main(["--out", str(path)]) == 0
    assert path.read_text(encoding="utf8") == printed
    path.write_text("keep", encoding="utf8")
    with pytest.raises(SystemExit) as caught:
        replay.main(["--out", str(path)])
    assert caught.value.code == 2
    assert path.read_text(encoding="utf8") == "keep"
    assert not capsys.readouterr().out
