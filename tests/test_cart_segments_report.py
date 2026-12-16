"""Render the fixed offline replay without echoing any untrusted capture metadata."""

import base64
import hashlib
import json
import re
from copy import deepcopy

import pytest

from experiments.business import cart_segments_report as report


def rows():
    return json.loads(report.SAMPLE.read_bytes())["rows"]


def test_standalone_page_has_exact_style_script_and_all_replay_states():
    body = report.render(rows())
    assert len(body.encode()) < 100000 and "@@" not in body and "default-src 'none'" in body
    for tag in ("style", "script"):
        (text,) = re.findall("<" + tag + ">(.*?)</" + tag + ">", body, re.DOTALL)
        digest = base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
        assert tag + "-src 'sha256-" + digest + "'" in body
    for forbidden in (
        "fetch(",
        "XMLHttpRequest",
        "localStorage",
        "sessionStorage",
        "innerHTML",
        "unsafe-inline",
    ):
        assert forbidden not in body
    (literal,) = re.findall(r"^const cases = (.+);$", body, re.MULTILINE)
    cases = json.loads(literal)
    assert len(cases) == 12 and all(len(row["states"]) == 15 for row in cases.values())
    assert cases["G01"]["states"]["sr"] == cases["S06"]["states"]["sr"] == cases["G03"]["states"]["sr"]
    assert cases["G03"]["states"]["scw"]["count"] == 301
    assert cases["G03"]["states"]["srw"]["witnesses"] == [[0, 200, 100, 100]]


def test_only_explicit_source_runs_capture_and_the_two_reports_are_identical(tmp_path, monkeypatch):
    calls = []

    def capture(path):
        calls.append(path)
        return rows()

    monkeypatch.setattr(report.capture, "capture", capture)
    first, second = tmp_path / "offline.html", tmp_path / "rerun.html"
    assert report.main(["--out", str(first)]) == 0 and not calls
    args = ["--source", str(tmp_path), "--out", str(second)]
    assert report.main(args) == 0 and calls == [tmp_path]
    saved = second.read_bytes()
    assert saved == first.read_bytes() and b"\r" not in saved
    with pytest.raises(SystemExit):
        report.main(args)
    assert calls == [tmp_path] and second.read_bytes() == saved


@pytest.mark.parametrize("field", ["request", "extra", "read", "sequence"])
def test_reject_any_change_before_rendering_or_opening_output(tmp_path, monkeypatch, field, capsys):
    bad = deepcopy(rows())
    bad[3][field] = "private</script>"
    dest = tmp_path / "bad.html"
    with pytest.raises(ValueError):
        report.render(bad)
    monkeypatch.setattr(report.capture, "capture", lambda _: bad)
    with pytest.raises(SystemExit):
        report.main(["--source", str(tmp_path), "--out", str(dest)])
    assert not dest.exists()
    text = capsys.readouterr()
    assert "private" not in text.err + text.out


@pytest.mark.parametrize("invalid", [b'{"rows":[],"rows":[]}', b'{"rows":{},"extra":0}', b"null"])
def test_reject_invalid_or_ambiguous_sample_before_rendering(tmp_path, monkeypatch, invalid):
    altered = tmp_path / "sample.json"
    altered.write_bytes(invalid)
    monkeypatch.setattr(report, "SAMPLE", altered)
    dest = tmp_path / "invalid.html"
    with pytest.raises(SystemExit):
        report.main(["--out", str(dest)])
    assert not dest.exists()
