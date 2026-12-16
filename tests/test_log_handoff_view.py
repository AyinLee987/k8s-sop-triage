"""The local review view consumes original sources, never private sidecars or grades."""

import json
import sys

import pytest
from test_log_claim_evidence import _terminal
from test_log_funnel import INCLUDE, POD, page
from test_log_handoff_pages import record

from scripts import log_handoff_view as view
from triage import handoff_subject

INJECTION = "</script><img src=x onerror=alert(1)>"


def demo(path):
    raw = _terminal(record(("success", page())), ["frontend", INJECTION], ["Pod/frontend", "frontend"])
    path.write_text(json.dumps(raw), encoding="utf8")
    return raw


def test_offline_single_file_renders_only_projected_data(tmp_path):
    src = tmp_path / "FL02-r1.json"
    raw = demo(src)
    (tmp_path / "log_handoff.json").write_text(INJECTION)
    out = tmp_path / "html" / "review.html"
    assert view.build(src, out) == {"runs": 1, "pages": 1, "claims": 4, "without_claim_index": 0}
    text = out.read_text(encoding="utf8")
    assert "default-src 'none'" in text and "innerHTML" not in text
    assert "src=" not in text and "href=" not in text and "fetch(" not in text
    for token in ("private", POD, INJECTION, INCLUDE, "tool_call_id", "2026-", "boutique", view.MARKER):
        assert token not in text
    rows = json.loads(text.split('id="data">')[1].split("</script>")[0])
    assert rows == [{"name": "FL02-r1", **handoff_subject.inspect(raw)}]
    assert view.render(rows) == text
    with pytest.raises(FileExistsError):
        view.build(src, out)
    assert out.read_text(encoding="utf8") == text


def test_inert_json_even_for_closing_tags():
    text = view.render([INJECTION])
    assert INJECTION not in text
    assert json.loads(text.split('id="data">')[1].split("</script>")[0]) == [INJECTION]


def test_complete_named_cohort_and_missing_reports_stay_separate(tmp_path):
    from scripts.trajectory_cost import FILES

    out = tmp_path / "view.html"
    for name in FILES[:-1]:
        demo(tmp_path / name)
    with pytest.raises(ValueError):
        view.build(tmp_path, out)
    assert not out.exists()
    src = tmp_path / FILES[-1]
    raw = demo(src)
    raw["messages"][-1]["content"] = raw["result"] = "unfinished {"
    src.write_text(json.dumps(raw), encoding="utf8")
    assert view.build(tmp_path, out) == {"runs": 24, "pages": 24, "claims": 23 * 4, "without_claim_index": 1}


def test_errors_do_not_leave_an_artifact_or_copy_private_text(tmp_path, monkeypatch, capsys):
    src = tmp_path / "FL02-r1.json"
    out = tmp_path / "view.html"
    raw = demo(src)
    raw["num_compactions"] = 1
    src.write_text(json.dumps(raw), encoding="utf8")
    monkeypatch.setattr(sys, "argv", ["log_handoff_view", str(src), "--out", str(out)])
    with pytest.raises(SystemExit) as stop:
        view.main()
    assert stop.value.code == 2 and not out.exists()
    error = capsys.readouterr().err
    assert "Could not build" in error and POD not in error and str(tmp_path) not in error


def test_other_input_names_or_output_extensions_are_not_accepted(tmp_path):
    src = tmp_path / "trace.json"
    demo(src)
    with pytest.raises(ValueError):
        view.build(src, tmp_path / "review.html")
    src = tmp_path / "FL02-r1.json"
    demo(src)
    with pytest.raises(ValueError):
        view.build(src, tmp_path / "review.js")
