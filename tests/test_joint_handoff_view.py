import json

import pytest

from scripts import joint_handoff_view as view


def test_single_slot_and_script_breakout(tmp_path, monkeypatch):
    file = tmp_path / "template"
    monkeypatch.setattr(view, "TEMPLATE", file)
    payload = {"q": "</script><b>not markup</b>"}
    for text in ("", view.TOKEN * 2):
        file.write_text(text, encoding="utf8")
        with pytest.raises(ValueError):
            view.render(payload)
    file.write_text(view.TOKEN, encoding="utf8")
    encoded = view.render(payload)
    assert "<" not in encoded and json.loads(encoded) == payload


def test_display_subset(monkeypatch):
    lock = view.score.run.checked()
    results = {}
    for case, arms in lock["mapping"].items():
        row = {
            "status": "missing",
            "extra": [None, None],
            "causes": [{}] * (2 if case.startswith("FL08") else 1),
            "shipping": "unknown",
            "refs": [],
            "lines": [],
            "hidden": "do not include",
        }
        results[case] = {
            k: {"source": a, "copies": [row] * (1 if k == "O" else 2)}
            for k, a in {"O": "O", **arms}.items()
        }
    monkeypatch.setattr(view.score, "verified", lambda: {"cases": results})
    x = view.frames()
    text = view.render(x)
    assert x["focus"] == "FL08-r1"
    assert "do not include" not in text and view.TOKEN not in text
    assert x["cases"]["FV08-r2"]["arms"]["J"]["source"] == "N"
    results["FV08-r2"]["J"]["source"] = "J"
    with pytest.raises(ValueError):
        view.frames()


def test_template_no_external_requests():
    text = view.TEMPLATE.read_text(encoding="utf8")
    assert text.count(view.TOKEN) == 1
    for element in ("compare", "evidence", "cases", "arms", "reuse", "selection"):
        assert f'id="{element}"' in text
    assert all(x not in text for x in ("https://", "http://", "fetch(", ".innerHTML"))


def test_published_page():
    frames = view.frames()
    assert len(frames["cases"]) == 6
    assert view.PAGE.read_text(encoding="utf8") == view.render(frames)
