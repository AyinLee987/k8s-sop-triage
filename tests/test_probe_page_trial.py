"""Archive inputs preserve untrusted old drafts, scope, and rolling aliases."""

import json

import pytest

from scripts import probe_page_trial as x


def test_pairs():
    jobs, packets, sign = x.prepare()
    assert sign == "490a378fbc45ff85c67ef15c7d70dab5d0d628798efddb39827d67ff39e4827e"
    assert len(jobs) == 48
    cells = {(i, a, m): packets[k] for k, (i, a, m) in jobs.items()}
    for i in range(2, 14):
        for a in x.ARMS:
            first, second = (cells[i, a, m] for m in x.MENUS)
            assert first["replies"] == second["replies"][::-1]
            for packet in (first, second):
                prompt = packet["input"]["prompt"]
                assert x.t.AUDIT not in prompt and "不使用工具" not in prompt
                assert all(r not in prompt for r in packet["replies"])
                assert prompt.endswith(x.SHORT if a == "G" else x.t.OUTPUT)
                assert ("slow 按原表行序" in prompt) == (a == "C")
                assert "旧稿（仅作记录）" in prompt
            p, o = first["replies"]
            _lanes, cols, names = x.t.aliases(i)
            assert [r[0] for r in json.loads(p.split("] ", 1)[1])] == [
                names[k] for k in cols
            ]
            assert o.startswith("甲路 ") and "\n\n乙路 " in o and o.count("12 笔") == 2
        for m in x.MENUS:
            g, c = (cells[i, a, m] for a in x.ARMS)
            assert g["replies"] == c["replies"]
            assert g["input"]["prompt"].removesuffix(x.SHORT) == c["input"][
                "prompt"
            ].removesuffix(x.t.OUTPUT)


def test_shape():
    row = {"lead": "暂缓", "network": False, "why": "缺少时间。"}
    g = {"alpha": row, "beta": row}
    c = {**g, "slow": [-1] * 6}
    assert x.validate(g, "G") == g and x.validate(c, "C") == c
    for rec, arm in [(g, "C"), (c, "G"), ({**c, "slow": [False] * 6}, "C")]:
        with pytest.raises(ValueError):
            x.validate(rec, arm)


def test_no_launch_on_missing_archive_or_repeat(tmp_path):
    k, d, _ = x.prepare()
    a = k["001"][1]
    folder = tmp_path / "run"
    with pytest.raises(FileNotFoundError):
        x.session(folder, d["001"], a, audit=True)
    assert not folder.exists()
    folder.mkdir()
    with pytest.raises(ValueError):
        x.session(folder, d["001"], a, audit=False)
    (folder / "library.json").write_text("[]")
    with pytest.raises(ValueError):
        x.session(folder, d["001"], a, audit=True)
