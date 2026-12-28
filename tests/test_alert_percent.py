import csv
from pathlib import Path

import pytest

from scripts import alert_percent as p


def test_extract_interval_and_decimal():
    text = "限流 85–89% 与 0% 以及 0.3％、3%–5%"
    hits = p.extract(text)
    assert [r["raw"] for r in hits] == ["85–89%", "0%", "0.3％", "3%", "5%"]
    assert all(text[r["at"] :].startswith(r["raw"]) for r in hits)


def test_lookup_requires_same_field_and_exact_service_and_support(monkeypatch):
    monkeypatch.setattr(p, "LINES", {("sample", "frontend"): 1})
    table = [
        (13, "frontend", "frontend-01", "w", 5, "46/353"),
        (13, "frontend", "frontend-01", "b", 5, ""),
        (13, "adservice", "adservice-02", "w", 5, "14/105"),
    ]

    def match(line="frontend 13%（46/353）", owner="s", scope="a"):
        return p.match(
            "sample",
            13,
            "frontend",
            owner,
            scope,
            [{"content": line}],
            "frontend 13%",
            table,
        )

    assert match() == (3, 2, 1, 1, 5, "46/353", 1)
    assert match(scope="b")[:3] == (3, 1, 0)
    assert not match(owner="c")[-1]
    assert not match("frontend 146/353")[-1]
    assert not match("adservice 46/353")[-1]
    table.append((14, "frontend", "frontend-02", "w", 6, "46/324"))
    assert not match()[-1]


def test_blind_reading(tmp_path):
    blocks = {("sample", "summary"): "frontend 13%"}
    p.pack(tmp_path, blocks)
    code = ["01", 1, "frontend", "l", "s", "a", "c", "测试"]
    for reader in "ab":
        p.h.put(tmp_path / reader / "votes.json", {"numbers": [code], "missed": []})
    assert p.read(tmp_path, blocks, "a")["sample", "summary", 1] == tuple(code[2:7])
    with pytest.raises(ValueError):
        p.read(tmp_path, {("sample", "summary"): "frontend 12%"}, "b")
    (tmp_path / "a" / "votes.json").write_text(
        '{"numbers":[],"missed":[]}', encoding="utf8"
    )
    with pytest.raises(ValueError):
        p.read(tmp_path, blocks, "a")


def test_published_readings():
    path = Path(__file__).resolve().parents[1] / "docs" / "ALERT_PERCENT.csv"
    with path.open(encoding="utf8", newline="") as fp:
        rows = list(csv.DictReader(fp))
    assert tuple(rows[0]) == p.HEAD and len({x["case"] for x in rows}) == 24
    assert sum(x["block"] == "unparsed" for x in rows) == 4
    scoped = [x for x in rows if x["kind"] not in ("", "n")]
    assert len(scoped) == 17
    assert len({(x["case"], x["block"], x["tag"]) for x in scoped}) == 15
    assert len({x["case"] for x in scoped}) == 7
    assert len({x["case"].split("-")[0] for x in scoped}) == 4
    assert sum(x["same_level"] == "1" for x in scoped) == 7
    assert all(
        x["owner"] == "s" and x["fraction"] for x in scoped if x["same_level"] == "1"
    )
