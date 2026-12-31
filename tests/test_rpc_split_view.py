import json

import pytest

from scripts import rpc_split_view as view


def test_page_shell():
    raw = view.TEMPLATE.read_text("utf8")
    assert view.TOKEN in raw and raw.count(view.TOKEN) == 1
    assert all(
        x not in raw for x in ("https://", "http://", "fetch(", "innerHTML", "eval(")
    )
    for key in ("timing", "tcp", "blind", "decisions", "reference"):
        assert f'id="{key}"' in raw


def test_template_reject_multiple_slots(tmp_path, monkeypatch):
    template = tmp_path / "slot"
    monkeypatch.setattr(view, "TEMPLATE", template)
    for raw in ("missing", view.TOKEN * 2):
        template.write_text(raw)
        with pytest.raises(ValueError):
            view.render({"cases": {}})
    template.write_text(view.TOKEN)
    raw = {"value": "</script><script>"}
    assert json.loads(view.render(raw)) == raw
    assert "<" not in view.render(raw)


def sample():
    bench = view.s.audit.fixture.CASES
    pages = {}
    verdicts = {"rows": {}, "reviews": {}, "results": {"cases": {}}}
    for j, (case, expected) in enumerate(bench.items()):
        slot = {
            "service": view.s.TARGET,
            "container": "server",
            "success": 33,
            "failed": 1,
            "成功中超过100ms次数": 33,
            "extra": "not public",
        }
        tcp = {
            w: {
                view.s.TARGET: {
                    "fast": 12,
                    "slow": 0,
                    "unknown": 0,
                    "connect_median_ms": 1.001,
                    "rtt_median_ms": 0.999,
                }
            }
            for w in ("healthy", "incident")
        }
        counts = [602.0, 595.1, 4.2, 0.5]
        values = {
            k: {"n": 280, "median_ms": d, "slow": 273 if d > 150 else 0}
            for k, d in zip(view.s.audit.fixture.PARTS, counts, strict=True)
        }
        if j == 3:
            tcp["incident"] = None
        pages[case] = {
            "initial": {"存活检查": {"rows": {"E01": slot}}},
            "tcp": tcp,
            "timing": values if j != 2 else None,
            "private": "not public",
        }
        verdicts["results"]["cases"][case] = {"expected": expected}
        sample = {"side": "service", "part": "before", "parallel": "cartservice"}
        row = {
            "first": {**sample, "tool": view.s.TOOLS[j]},
            "tcp": None,
            "split": sample,
            "none": {**sample, "side": "undecided"},
            "total": {**sample, "side": "path", "parallel": "productcatalogservice"},
        }
        verdicts["rows"][case] = {"1": row, "2": {**row, "first": None}}
        verdicts["reviews"][case] = {
            n: {
                k: {"support": "partial", "conflict": "yes" if k == "total" else "no"}
                if r and k != "none"
                else None
                for k, r in rows.items()
            }
            for n, rows in verdicts["rows"][case].items()
        }
    return pages, verdicts


def test_frames(monkeypatch):
    pages, scores = sample()
    monkeypatch.setattr(view.s, "verified", lambda: pages)
    monkeypatch.setattr(view.scoring, "verified", lambda: scores)
    data = view.frames()
    assert len(data["cases"]) == 4
    assert data["cases"]["H04"]["tcp"]["incident"] is None
    assert data["cases"]["H03"]["timing"] is None
    assert data["cases"]["H01"]["reviews"]["1"]["total"]["conflict"] == "yes"
    assert data["cases"]["H01"]["reviews"]["2"]["first"] is None
    assert "not public" not in view.render(data)
    scores["results"]["cases"]["H02"]["expected"] = "network"
    with pytest.raises(ValueError):
        view.frames()


def test_published_page():
    frames = view.frames()
    assert len(frames["cases"]) == 4
    assert view.PAGE.read_text(encoding="utf8") == view.render(frames)
    assert sum(x["timing"]["total"]["n"] for x in frames["cases"].values()) == 1221
    assert all(len(x["reviews"]) == 2 for x in frames["cases"].values())
    assert all("evidence" not in view.s.h.encode(x) for x in frames["cases"].values())
