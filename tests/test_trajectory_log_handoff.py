"""The optional evidence handoff must not influence blind review or candidate generation."""

import json
from uuid import UUID

import pytest
from test_log_funnel import page
from test_log_handoff_pages import record
from test_log_stages import page as empty

from scripts import trajectory_review as cli
from triage import log_handoff


def test_handoff_never_changes_packets_queue_or_edits(tmp_path, monkeypatch):
    raw = record(("success", page()), ("no_data", empty()))
    src = tmp_path / "trace.json"
    cli.write(src, raw)
    before = src.read_bytes()
    ticket = UUID(int=4567)
    monkeypatch.setattr(cli.uuid, "uuid4", lambda: ticket)
    a = tmp_path / "original"
    b = tmp_path / "handoff"
    options = {"review_queue": True, "tool_checks": True, "query_arguments": True, "frontend_clock": True}
    first = cli.prepare(src, a, **options)
    second = cli.prepare(src, b, **options, log_handoff=True)
    assert second == {**first, "log_handoff_notes": 1}
    assert not list(a.rglob("log_handoff.*"))
    folder = b / "local" / ticket.hex
    for p in a.rglob("*"):
        if p.is_file() and p.name not in ("review.md", "summary.json"):
            assert p.read_bytes() == (b / p.relative_to(a)).read_bytes()
    output = cli.read_response(folder / "log_handoff.json")
    assert output == log_handoff.inspect(raw)
    view = log_handoff.markdown(output)
    assert view in (folder / "review.md").read_text(encoding="utf8")
    index = (b / "local/log_handoff.md").read_text(encoding="utf8")
    assert f"({ticket.hex}/review.md)" in index and "1 / 32" in index and "空页" in index
    assert "| 总计 | 2 | 1 | 0 | 0 | 1 | 0 | 0 |" in index
    assert all(
        text not in index + json.dumps(output)
        for text in ("private", "frontend-", "2026-", "boutique", "-60", "tool_call_id")
    )
    assert src.read_bytes() == before


@pytest.mark.parametrize("bad", [{"num_llm_calls": 1}, {"num_compactions": 1}, {"num_compactions": False}])
def test_skip_uncertain_turns_without_blocking_another_report(tmp_path, bad):
    raw = record(("success", page()))
    cli.write(tmp_path / "FL01-r1.json", raw | bad)
    cli.write(tmp_path / "FL01-r2.json", raw)
    out = tmp_path / "checks"
    cli.main([str(tmp_path), "--out", str(out), "--log-handoff"])
    assert len(list((out / "packets").glob("*.json"))) == 2
    assert cli.read_response(out / "local/summary.json")["log_handoff_notes"] == 1
    index = (out / "local/log_handoff.md").read_text(encoding="utf8")
    assert "FL01-r2" in index and "FL01-r1" not in index


def test_only_enabled_for_preparation(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as info:
        cli.main(["trace.json", "--batch", "a", "--replies", "b", "--out", str(out), "--log-handoff"])
    assert info.value.code == 2 and not out.exists()
    with pytest.raises(TypeError):
        cli.prepare(tmp_path, out, log_handoff=1)
    assert not out.exists()
