"""Synthetic published rows only, including missing windows and split decisions."""

import json
from copy import deepcopy

import pytest

from scripts import jitter_trace as app


def observation(i):
    bins = {
        "fast": 8,
        "slow": 3,
        "unknown": 1,
        "connect_median_ms": 1.5,
        "rtt_median_ms": 1,
        "retransmitted": 1,
    }
    return {
        "observed": {"elapsed": 400 + i},
        "cues": {
            "ticket": {"p50": 290 + i, "p90": 540, "p99": 600},
            "calls": 15 + i,
            "failed_steps": [3, 7],
            "front": {"step": i, "digest": "omit-me"},
            "notes": [
                {"at": 0.011, "returned": []},
                {"at": 123.4, "returned": [1, 2, 4], "digest": "omit-me"},
            ],
        },
        "probe": {
            "rows": [
                {"service": "cartservice", "mode": "grpc", "slow": 9},
                {
                    "service": app.TARGET,
                    "mode": "grpc",
                    "success": 34,
                    "failed": 0,
                    "unknown": 0,
                    "slow": 29,
                },
            ]
        },
        "recovered": [],
        "connections": {
            "incident": {app.TARGET: bins, "cartservice": "omit-me"},
            "healthy": {app.TARGET: {**bins, "fast": 11, "slow": 0}},
        },
        "clocks": {"incident": {"type": "supplement"}, "healthy": {"type": "primary"}},
        "simple": None,
    }


def report():
    return {
        "recommendation": [["app"], ["network"]],
        "stable": "split",
        "copies": ["no", "yes"],
        "details": [{"credited": 1}, {"credited": 2}],
        "extra": 1,
        "unused": "omit-me",
    }


@pytest.fixture
def published(monkeypatch):
    items = {f"H0{i}": observation(i) for i in (4, 3, 2, 1)}
    cases = {k: {"G": report(), "F": report()} for k in items}
    scenes = {
        f"R318-{k}": {
            "main": {"adjacent": [0, 15], "unique": [0, 8]},
            "all": {"adjacent": [5, 10], "unique": [2, 5]},
        }
        for k in items
    }
    scenes["R316-H01"] = None
    monkeypatch.setattr(app.score, "verified", lambda: {"cases": cases})
    monkeypatch.setattr(app.score, "load_inputs", lambda: {"observations": items})
    monkeypatch.setattr(app.overtake, "verified", lambda: {"scenes": scenes})
    return items, cases, scenes


def test_joins_by_scene_and_exports_only_public_fields(published):
    items, cases, scenes = published
    cases["H01"]["original"] = {
        **report(),
        "recommendation": [None],
        "stable": "missing",
        "copies": ["missing"],
    }
    items["H01"]["simple"] = [app.TARGET, "path"]
    items["H02"]["simple"] = [app.TARGET, "service"]
    items["H03"]["simple"] = ["cartservice", "path"]
    scenes["R318-H02"]["main"]["unique"] = [1, 6]
    saved = deepcopy(published)
    rows = app.frames()
    assert [r["case"] for r in rows] == ["H01", "H02", "H03", "H04"]
    assert [r["truth"] for r in rows] == ["network", "app", "app", "network"]
    assert [r["simple"] for r in rows] == ["path", "service", None, None]
    assert [r["front"] for r in rows] == [1, 2, 3, 4]
    r = rows[0]
    assert r["ticket"] == {"p50": 291, "p90": 540, "p99": 600}
    assert (r["calls"], r["failed"], r["elapsed"]) == (16, [3, 7], 401)
    assert r["notes"] == [[0.011, 0], [123.4, 3]]
    assert r["check"] == [34, 29, 0]
    assert r["clock"] == ["primary", "supplement"]
    assert (r["healthy"]["fast"], r["incident"]["fast"]) == (11, 8)
    assert (r["adjacent"], r["unique"]) == ([0, 15], [0, 8])
    assert rows[1]["unique"] == [1, 6]
    assert list(r["arms"]) == ["original", "F", "G"]
    assert r["arms"]["original"]["labels"] == [None]
    assert r["arms"]["G"] == {
        "labels": [["app"], ["network"]],
        "copies": ["no", "yes"],
        "stable": "split",
        "cart": 1,
        "extra": 1,
    }
    assert "omit-me" not in app.h.encode(rows)
    assert published == saved


def test_preserves_missing_windows_empty_arms_and_unavailable_front_page(published):
    items, cases, scenes = published
    item = items["H04"]
    item["cues"].update(front=None, notes=[])
    item["connections"]["incident"] = None
    item["clocks"]["incident"]["type"] = "unverified"
    item["probe"]["rows"].pop()
    cases["H04"] = {}
    scenes["R318-H04"] = None
    row = app.frames()[-1]
    assert row["front"] is row["incident"] is row["adjacent"] is row["unique"] is None
    assert row["clock"] == ["primary", "unverified"]
    assert row["healthy"] and row["check"] == [None, None, None]
    assert row["notes"] == [] and row["arms"] == {}


def test_failed_window_uses_only_its_verified_recovered_count(published):
    items, _, _ = published
    item = items["H01"]
    item["probe"]["rows"][1].update(failed=2, slow=None)
    item["recovered"].append({"index": 1, "service": "cartservice"})
    assert app.frames()[0]["check"] == [34, None, 2]
    item["recovered"].append(
        {
            "index": 2,
            "service": app.TARGET,
            "counter": {"success": 34, "failed": 2, "unknown": 0, "slow": 31},
        }
    )
    assert app.frames()[0]["check"] == [34, 31, 2]
    item["recovered"][-1]["counter"]["success"] = 35
    with pytest.raises(ValueError):
        app.frames()


def test_template_safely_embeds_json_and_has_exactly_one_slot(monkeypatch):
    class Template:
        text = app.TOKEN

        def read_text(self, encoding):
            assert encoding == "utf8"
            return self.text

    template = Template()
    monkeypatch.setattr(app, "TEMPLATE", template)
    rows = [{"text": "</script>"}]
    assert "<" not in app.render(rows)
    assert json.loads(app.render(rows)) == rows
    with pytest.raises(ValueError):
        app.render([])
    for template.text in ("", app.TOKEN * 2):
        with pytest.raises(ValueError):
            app.render(rows)


def test_release_and_manual_cross_references():
    rows = app.frames()
    assert rows[2]["passages"] == {"original": [49], "F": [74, 52], "G": [52, 58]}
    assert rows[1]["passages"] == {"original": [85], "F": [48, 52], "G": [56, 49]}
    assert rows[2]["check"] == [36, 36, 0] and rows[2]["adjacent"] == [4, 26]
    assert rows[0]["incident"] is None and rows[3]["incident"]["slow"] == 12
    assert app.render(rows) == app.PAGE.read_text(encoding="utf8")
