"""Offline browser report is derived from recorded observations and recomputed grades."""

import json
import re

import pytest

from experiments.business import demo, report


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    root = tmp_path_factory.mktemp("controls") / "demo"
    demo.run(root)
    return root


def test_export_projects_only_known_facts_and_alignment(sample, tmp_path):
    out = tmp_path / "view.html"
    report.render(sample, out)
    html = out.read_text(encoding="utf-8")
    assert "default-src 'none'" in html
    assert "innerHTML" not in html and "<script src" not in html
    assert not re.search("[a-f0-9]{24}", html)
    assert not any(word in html for word in ["seed", "answers", "trace_gap", "window_gap", "source_hash"])
    groups = json.loads(html.split('id="data">')[1].split("</script>")[0])
    fixed, latest, clean = groups
    assert fixed["passes"] == {"original": 6, "closed": 6, "fork": 15}
    assert latest["passes"] == {"original": 8, "closed": 15, "fork": 15}
    assert clean["passes"] == dict.fromkeys(["original", "closed", "fork"], 15)
    for a, b, c in zip(*(g["records"] for g in groups)):
        assert a["index"] == b["index"] == c["index"]
        assert a["cutoff"] == b["cutoff"] == c["cutoff"]
        assert a["closed"]["steps"] == a["original"]["steps"]
        if not a["original"]["pass"]:
            assert a["fork"]["step"] == 4 and a["fork"]["cost"] == 1
        if not b["original"]["pass"]:
            assert b["closed"]["step"] == 5 and b["closed"]["cost"] == 0
        assert c["fork"]["step"] is None
    with pytest.raises(FileExistsError):
        report.render(sample, out)


@pytest.mark.parametrize("item", ["comparison.json", "receipt.json", "reviews", "attempts"])
def test_export_rejects_modified_input_before_writing(tmp_path, sample, item):
    branch = sample / "fixed-key/fork"
    path = branch / item
    if path.is_dir():
        path = next(path.iterdir())
    backup = path.read_bytes()
    try:
        path.write_bytes(b"{}\n" if item != "receipt.json" else b'{"before":{}}')
        with pytest.raises(ValueError):
            report.render(sample, tmp_path / "bad.html")
        assert not (tmp_path / "bad.html").exists()
    finally:
        path.write_bytes(backup)
