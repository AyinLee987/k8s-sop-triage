"""Local proof and decision transport must not become an arbitrary answer editor."""

import base64
import hashlib
import io
import json
import re

import pytest
from test_incident_revision import _fixture, _options, _pending, _split

from scripts import incident_review as ui
from triage import incident_revision as review


def _inputs():
    h, r = _fixture()
    return {"history": h, "pending": _pending(r, True), **_options(h)}


def _decode(page):
    encoded = page.split('id="packet">')[1].split("</script>")[0]
    return json.loads(encoded)


def test_html_never_runs_model_text_or_includes_evidence_dumps(tmp_path):
    data = _inputs()
    _, r = _fixture()
    injection = '</script><script>WONTEXECUTE()</script><img src=x>\u2028引号"'
    r["root_causes"][0]["cause"] = injection
    r["root_causes"][1]["evidence"] = ["sensitive-not-for-export"]
    data["pending"] = {**_pending(r, True), "reasoning_content": "private chain"}
    original = review.encode(data)
    out = tmp_path / "test" / "local.html"
    assert ui.build(data, out) == {"state": "ready", "written": True}
    page = out.read_text(encoding="utf8")
    assert page.count("<script>") == 1 and page.count("</script>") == 2
    assert all(
        k not in page
        for k in (
            "<img",
            "private-req",
            "sensitive-not-for-export",
            "private chain",
            "innerHTML",
            "fetch(",
            "http://",
            "https://",
            "localStorage",
        )
    )
    assert "default-src 'none'" in page and "form-action 'none'" in page
    script = page.split("<script>")[1].split("</script>")[0]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in page
    assert _decode(page)["primary"][0]["claim"] == injection
    assert review.encode(data) == original
    with pytest.raises(FileExistsError):
        ui.build(data, out)
    assert out.read_text(encoding="utf8") == page


@pytest.mark.parametrize("choice", ["keep", "uncertain", "separate"])
def test_only_a_bound_choice_can_release_a_private_proposal(choice, tmp_path):
    raw = _inputs()
    inputs = ui._inputs(None, io.BytesIO(review.encode(raw)))
    assert inputs == raw
    page = tmp_path / "review.html"
    ui.build(inputs, page)
    packet = _decode(page.read_text(encoding="utf8"))
    decision = tmp_path / "decision.json"
    decision.write_bytes(
        review.encode({"binding": packet["binding"], "choice": choice})
    )
    out = tmp_path / "checked.json"
    result = ui.build(inputs, out, decision=decision)
    saved = json.loads(out.read_bytes())
    assert saved["choice"] == choice
    if choice == "separate":
        assert result["state"] == saved["state"] == "review_only"
        assert saved["proposal"]["explanation"] == packet["after"]
        assert len(saved["proposal"]["root_causes"]) == 1
        assert saved["separated"]["role"] == "secondary"
    else:
        assert result["state"] == saved["state"] == "unchanged"
        assert saved["proposal"] is saved["separated"] is None
    with pytest.raises(FileExistsError):
        ui.build(inputs, out, decision=decision)


@pytest.mark.parametrize(
    "bad", ["stale", "extra", "unknown", "duplicate", "expired", "mismatch"]
)
def test_no_output_for_tampered_decisions_or_inputs(tmp_path, bad):
    inputs = _inputs()
    decision = tmp_path / "vote.json"
    vote = _split(review.prepare(**inputs))
    if bad == "stale":
        vote["binding"] = "0" * 64
    elif bad == "extra":
        vote["report"] = {}
    elif bad == "unknown":
        vote["choice"] = "rewrite"
    elif bad == "expired":
        inputs["compacted"] = True
    elif bad == "mismatch":
        inputs["pending"]["content"] += " "
    value = review.encode(vote)
    if bad == "duplicate":
        value = b'{"choice":"keep",' + value[1:]
    decision.write_bytes(value)
    out = tmp_path / "checked.json"
    with pytest.raises(ValueError):
        ui.build(inputs, out, decision=decision)
    assert not out.exists()


def test_whole_study_path_and_no_packet_are_private(tmp_path, capsys):
    out = tmp_path / "review.html"
    ui.main(["--run", "FL10-r1", "--out", str(out)])
    assert not out.exists()
    assert json.loads(capsys.readouterr().out) == {
        "state": "no_review",
        "written": False,
    }
    ui.main(["--run", "FL09-r2", "--out", str(out)])
    assert json.loads(capsys.readouterr().out) == {"state": "ready", "written": True}
    data = _decode(out.read_text(encoding="utf8"))
    assert data["elapsed"] == 298
    assert data["measurement"]["slow_without_http_5xx_min"] == 293
    assert data["source"]["completion_lines"] == [36]
    assert data["source"]["error_line"] == 35
    assert re.fullmatch("[0-9a-f]{64}", data["binding"])
    assert data["primary"][0]["services"] == ["productcatalogservice"]
    assert "explanation" not in data
    with pytest.raises(SystemExit):
        ui.main(["--run", "../secret", "--out", str(out)])
    err = capsys.readouterr()
    assert not err.out and "secret" not in err.err and str(out) not in err.err


def test_malformed_stdin_rejected_before_writing(monkeypatch, tmp_path):
    inputs = _inputs()
    for raw in [
        b"{}",
        b"[]",
        b'{"bad":1,"bad":2}',
        b"\xff",
        review.encode({**inputs, "override": True}),
    ]:
        with pytest.raises(ValueError):
            ui._inputs(None, io.BytesIO(raw))
    monkeypatch.setattr(ui, "_LIMIT", 16)
    with pytest.raises(ValueError):
        ui._inputs(None, io.BytesIO(review.encode(inputs)))
    with pytest.raises(ValueError):
        ui.build(inputs, tmp_path / "not-html.json")
