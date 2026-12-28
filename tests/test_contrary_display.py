"""Compare the report view without starting the receiver."""

import json

import pytest

from scripts import contrary_display as view


def example():
    obj = {
        "root_causes": [
            {
                "object": "demo",
                "cause": "a|b\nc",
                "evidence": ["unchanged"],
                "explains": "possible",
            }
        ],
        "explanation": "a",
        "unexplained": ["pending"],
    }
    text = (
        "Earlier wording.\n"
        + chr(96) * 3
        + "json\n"
        + json.dumps(obj)
        + "\n"
        + chr(96) * 3
    )
    return obj, text


def change(name="cause", text="revised"):
    return {"field": name, "new": text, "root": 0}


def test_receiver_projection_and_unmodified_sections():
    obj, body = example()
    before = view.display(body, obj)
    assert "a/b c" in before and "pending" in before and "Earlier wording" not in before
    assert view.replay(body, obj).startswith("Earlier wording.\n")
    info, visible, short, long = view.projection(
        body, [change(), change("evidence.0", "new evidence")]
    )
    assert visible == "10" and 0 < short < long
    assert "revised" in info["conclusion"] and "一句话：a" in info["conclusion"]
    assert "new evidence" not in info["conclusion"]
    assert info["fields"][0]["old"] == "a|b\nc"


def test_same_rendered_cause_is_not_a_visible_edit():
    obj, body = example()
    info, visible, *_ = view.projection(body, [change(text="a/b c")])
    assert info["conclusion"] == view.display(body, obj)
    assert visible == "0"


def test_replay_raw_and_missing():
    obj, _ = example()
    text = json.dumps(obj)
    assert view.display(view.replay(text, obj), obj) == view.display(text, obj)
    with pytest.raises(ValueError):
        view.display("prose only", None)
    with pytest.raises(ValueError):
        view.display(text, {"root_causes": []})


@pytest.mark.parametrize(
    "changes",
    [
        [change(), change()],
        [change("evidence.0", "unchanged")],
        [change("role")],
        [change() | {"root": True}],
    ],
)
def test_invalid_comparison(changes):
    with pytest.raises(ValueError):
        view.projection(example()[1], changes)


def test_preview_encodes_text_as_data():
    sample = "value\n\n## heading\u2028<script>"
    edits = [change(text=sample)]
    brief = view.preview(edits, False)
    text = view.preview(edits, True)
    assert "value" not in brief and "\n## heading" not in text
    assert json.loads(text.splitlines()[-1].strip()) == sample


def test_public_display_does_not_treat_hidden_changes_as_transmitted():
    import csv

    with (view.edits.c.ROOT / "CONTRARY_DISPLAY.csv").open(
        encoding="utf8", newline=""
    ) as f:
        reader = csv.DictReader(f)
        records = list(reader)
        assert tuple(reader.fieldnames) == view.HEAD
    assert len(records) == 12
    assert sum(r["direct"] == "1" for r in records) == 7
    assert all(r["a_coverage"] == r["b_coverage"] for r in records)
    assert sum(r["a_strong"] == r["b_strong"] == "Y" for r in records) == 9
    for r in records:
        assert int(r["notice_chars"]) < int(r["quote_chars"])
        assert (r["field"] == "cause") == (r["direct"] == "1")
        assert (r["a_coverage"] == "F") == (r["direct"] == "1")
        for reader in "ab":
            start, size = int(r[reader + "_position"]), int(r[reader + "_size"])
            if r[reader + "_strong"] == "Y":
                assert 0 <= start < start + size <= int(r["conclusion_chars"])
            else:
                assert (start, size) == (-1, 0)
