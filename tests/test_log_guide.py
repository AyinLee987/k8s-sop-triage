import json
from copy import deepcopy
from dataclasses import replace
from uuid import UUID

import pytest
from test_log_request_replay import investigation
from test_visible_failures import CODE, pair

from scripts import review_source
from scripts import trajectory_review as cli
from triage import log_bundle, log_guide


@pytest.mark.parametrize("filler", [9, 10, 11])
def test_reversed_archive_and_short_source_do_not_shift_call_or_line(filler):
    err, done = pair()
    raw = investigation(["tiny"], [err, done, *["filler"] * filler])
    raw["tool_calls"].reverse()
    before = deepcopy(raw)
    note, pointers = log_guide.locate(raw)
    assert raw == before and log_guide.inspect(raw) == note
    assert note["tail"] == 10 and note["bytes"] <= 4096
    assert note["extra"] == 1 + (filler >= 10)
    assert note["entries"] == [
        {"kind": "pair", "lines": [1, 2], "first": [2] if filler < 10 else [], "call": 1, "visible_from": 3}
    ]
    assert pointers == ((json.dumps(err), json.dumps(done)),)
    text = log_guide.markdown(note) + json.dumps(note)
    assert "1、2" in text and "5xx" in text
    for s in ("private", "synthetic-id", "filler", "frontend", "http.", "request complete", "tool_call_id"):
        assert s not in text


def test_duplicate_witness_uses_actual_first_row_and_preserves_noncontiguous_lines():
    err, done = pair()
    raw = investigation([err, "other", done, done, *["shown"] * 8])
    note, pointers = log_guide.locate(raw)
    assert note["entries"][0]["first"] == [3]
    assert note["entries"][0]["lines"] == [1, 3]
    assert pointers[0] == (json.dumps(err), json.dumps(done))


@pytest.mark.parametrize("same", [True, False])
def test_no_pair_after_original_conflict_or_when_separated(same):
    err, done = pair()
    if same:
        raw = investigation([err, {**done, CODE: 200}, done, *["other"] * 10])
    else:
        raw = investigation([err, *["other"] * 10], [done, *["other"] * 10])
    note = log_guide.inspect(raw)
    assert note and all(e["kind"] == "line" for e in note["entries"])


@pytest.mark.parametrize("bad", [None, {}, {"tool_calls": []}, True])
def test_ineligible_or_missing_source(bad):
    assert log_guide.locate(bad) is None
    assert log_guide.locate(investigation(["only one row"])) is None


def test_payload_or_source_change_cannot_produce_partial_navigation(monkeypatch):
    original = log_bundle.choose

    def damaged(*a, **kw):
        return replace(original(*a, **kw), bytes=11)

    monkeypatch.setattr(log_bundle, "choose", damaged)
    raw = investigation([*pair(), *["other"] * 10])
    assert log_guide.locate(raw) is None


def test_option_inserts_only_local_positions_and_leaves_original_packets_alone(tmp_path, monkeypatch):
    src = tmp_path / "trace.json"
    cli.write(src, investigation([*pair(), *["other"] * 10]))
    original = src.read_bytes()
    a, b = tmp_path / "without", tmp_path / "with"
    ticket = UUID(int=73)
    monkeypatch.setattr(cli.uuid, "uuid4", lambda: ticket)
    base = cli.prepare(src, a, log_handoff=True, review_queue=True)
    assert cli.main([str(src), "--out", str(b), "--log-handoff", "--review-queue", "--log-guide"]) == 0
    assert cli.read_response(b / "local" / "summary.json") == {**base, "log_guide_notes": 1}
    assert not list(a.rglob("log_guide.*"))
    for path in a.rglob("*"):
        if path.is_file() and path.name not in ("review.md", "summary.json"):
            assert path.read_bytes() == (b / path.relative_to(a)).read_bytes()
    folder = b / "local" / ticket.hex
    raw = review_source.load(src, b, ticket.hex)
    note = cli.read_response(folder / "log_guide.json")
    assert note == log_guide.inspect(raw)
    assert log_guide.markdown(note) in (folder / "review.md").read_text(encoding="utf8")
    index = (b / "local/log_guide.md").read_text(encoding="utf8")
    assert ticket.hex + "/review.md" in index and "private" not in index
    assert src.read_bytes() == original


@pytest.mark.parametrize("flag", [0, 1, None, "yes", []])
def test_strict_flag_and_prepare_only(tmp_path, flag):
    with pytest.raises(TypeError):
        cli.prepare(tmp_path / "trace.json", tmp_path / "out", log_guide=flag)
    with pytest.raises(SystemExit):
        cli.main(["trace.json", "--out", "out", "--batch", "x", "--replies", "y", "--log-guide"])
