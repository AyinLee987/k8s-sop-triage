"""Contradictory completion rows are linked but must never be presented as a request pair."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from experiments.log_sample import conflict_cases, report_cases, report_visibility
from scripts import log_excerpt_view as terminal
from scripts import trajectory_review as cli
from triage import log_guide


def _cases():
    return {case.key: case for case in conflict_cases.pairs()}


def test_cross_call_references_preserve_original_row_order_and_reading_budget():
    same = other = added = 0
    for case in _cases().values():
        original, old = log_guide.locate(case.conflict, include_conflicts=False)
        note, pointers = log_guide.locate(case.conflict)
        assert note["entries"][: len(old)] == original["entries"]
        assert pointers[: len(old)] == old
        assert log_guide.inspect(case.control) == original
        if not case.same:
            other += 1
            assert note == original and pointers == old
            continue
        same += 1
        assert note["version"] == 3
        assert note["extra"] == original["extra"] + 1 <= 20
        assert note["bytes"] <= 4096
        target = note["entries"][-1]
        assert target == {
            "kind": "conflict",
            "call": 1 if case.reverse else 2,
            "visible_from": 3,
            "lines": [case.line],
            "first": [],
            "against": {"call": 2 if case.reverse else 1, "visible_from": 2, "line": 37, "first": True},
        }
        calls = case.conflict["tool_calls"]
        a, b = pointers[-1]
        assert calls[target["call"] - 1]["result"]["data"].splitlines()[case.line - 1] == a
        assert calls[target["against"]["call"] - 1]["result"]["data"].splitlines()[36] == b
        assert json.loads(a)["http.resp.status"] == 200 and json.loads(b)["http.resp.status"] == 500
        diff = len(f"\n[p2 l{case.line}] {a}".encode())
        assert note["bytes"] - original["bytes"] == diff
        added += diff
        output = log_guide.markdown(note)
        assert "矛盾" in output and "同请求错误与 5xx" not in output
        assert all(
            marker not in output + json.dumps(note) for marker in ("qA000", "frontend-alpha", "http.req.id")
        )
    assert (same, other, added) == (40, 160, 8620)


@pytest.mark.parametrize("kind", ["first", "short", "collision", "unverified", "bad_scope", "blank"])
def test_ignore_nonmatching_sources_even_when_status_is_200(kind):
    err, done = report_cases._pair("qA000")
    ok = {**done, "http.resp.status": 200}
    other = {**ok, "http.req.id": "qD000"}
    second = {1: other, 5: ok, 30: other}
    if kind == "first":
        second[40] = ok
    if kind == "short":
        second[5] = {**ok, "http.resp.status": "200"}
    if kind == "collision":
        second[5] = {**ok, "timestamp": "2026-01-02T14:01:01.042Z"}
    if kind == "bad_scope":
        second[8] = {**other, "container": "sidecar"}
    if kind == "blank":
        second[5] = {**ok, "http.req.id": ""}
    raw = report_cases._record({36: err, 37: done}, second, "日志无错误", specific=False, reverse=False)
    if kind == "unverified":
        raw["tool_calls"][1]["result"]["data"] += "changed"
    assert log_guide.locate(raw) == log_guide.locate(raw, include_conflicts=False)


def test_reload_rebuilds_and_checks_both_separate_archive_citations(tmp_path):
    class Console(io.StringIO):
        def isatty(self):
            return True

    raw = list(report_visibility._probes())[1].raw
    src = tmp_path / "trace.json"
    folder = tmp_path / "review"
    cli.write(src, raw)
    cli.prepare(src, folder, log_guide=True)
    (ticket,) = cli.read_response(folder / "local/index.json")
    arg = [str(src), "--batch", str(folder), "--ticket", ticket, "--entry", "2"]
    out = Console()
    with redirect_stdout(out):
        terminal.main(arg)
    rows = out.getvalue().splitlines()
    assert len(rows) == 2
    assert rows[0].startswith("[status conflict, call=2 line=5 extra] ")
    assert rows[1].startswith("[compare only, call=1 line=37 first] ")
    for row, code in zip(rows, (200, 500), strict=True):
        obj = json.loads(json.loads(row.split("] ", 1)[1]))
        assert obj["http.resp.status"] == code
    path = folder / "local" / ticket / "log_guide.json"
    note = cli.read_response(path)
    note["entries"][-1]["against"]["line"] = 36
    path.write_text(json.dumps(note), encoding="utf8")
    changed = Console()
    with redirect_stdout(changed), redirect_stderr(io.StringIO()), pytest.raises(SystemExit):
        terminal.main(arg)
    assert not changed.getvalue()


@pytest.mark.parametrize("fault", [{"call": 2}, {"line": False}, {"first": 1}, {"visible_from": 0}])
def test_cannot_mislabel_same_call_or_malformed_reference(fault):
    note, pointers = log_guide.locate(list(report_visibility._probes())[1].raw)
    note["entries"][-1]["against"].update(fault)
    assert terminal._render(note["entries"][-1], pointers[-1]) is None
