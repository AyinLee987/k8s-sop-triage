from pathlib import Path

import pytest

from scripts import monitor_quota_transfer as t


def test_screen_never_calls_a_phase_or_delay_a_conversion():
    text = "001 CPU 上限 25m，观测到延迟 25ms\n002 落在每 100ms 周期的第 70ms"
    r = t.screen(text)
    assert r["m25"] == 1 and r["legacy"] == 0
    assert r["limit_and_time"] == r["wording"] == 1
    assert not t.screen("001 125m，0.25m，25ms")["m25"]
    assert t.screen("001 CPU limit 25m，每 100ms 只有 25ms 配额。")["legacy"] == 1


def test_blind_sets_require_each_whole_report(tmp_path: Path):
    docs = {f"{i}-sol": f"001 文本 {i}\n" for i in range(8)}
    assert list(t.mapping(docs, "A").values()) != list(t.mapping(docs, "B").values())
    for arm in "AB":
        folder = tmp_path / arm
        folder.mkdir()
        for tag, name in t.mapping(docs, arm).items():
            (folder / f"{tag}.txt").write_text(docs[name], encoding="utf8")
    t.verify_panels(docs, tmp_path)
    assert t.tally(docs)["sol"]["reports"] == 8
    (tmp_path / "A" / "A01.txt").write_text("001 damaged", encoding="utf8")
    with pytest.raises(ValueError):
        t.verify_panels(docs, tmp_path)
