"""Offline display controls using an in-memory test terminal and temporary synthetic reviews."""

import io
import json
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from pathlib import Path

import pytest
from test_log_request_replay import investigation, pair

from scripts import log_excerpt_view as view
from scripts.trajectory_review import prepare
from triage import log_guide

_TICKET = "abc1" * 8
_SECRET = "private-other-entry"
_TEXT = ('"quoted"\x1b]52;c;payload\a\r\n\t\\\u202e中文', "done")
_NOTE = {
    "version": 1,
    "entries": [
        {"call": 7, "visible_from": 2, "kind": "pair", "lines": [1, 11], "first": [11]},
        {"call": 3, "visible_from": 4, "kind": "line", "lines": [6], "first": []},
    ],
}
_POINTERS = (_TEXT, (_SECRET,))
_SCRIPT = Path(view.__file__)


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def _args(source, batch, ticket, entry):
    return [str(source), "--batch", str(batch), "--ticket", ticket, "--entry", entry]


def _write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def _invoke(argv, out, err):
    with redirect_stdout(out), redirect_stderr(err):
        view.main(argv)


def _reject(argv, out, err):
    with pytest.raises(SystemExit) as failure:
        _invoke(argv, out, err)
    assert failure.value.code == 2 and failure.value.__context__ is None
    assert out.getvalue() == ""
    assert err.getvalue() in {
        "Invalid viewing arguments. Use --help.\n",
        "Cannot display this entry. Check the local review and use an interactive terminal.\n",
    }


@pytest.fixture
def terminal():
    return _Terminal(), io.StringIO()


@pytest.fixture
def example(tmp_path, monkeypatch):
    source = tmp_path / _SECRET
    batch = tmp_path / "review"
    guide = batch / "local" / _TICKET / "log_guide.json"
    guide.parent.mkdir(parents=True)
    _write(guide, _NOTE)
    accesses = []

    def read(src, root, ticket):
        accesses.append((src, root, ticket))
        return {"private": _SECRET}

    def locate(raw):
        assert raw == {"private": _SECRET}
        return deepcopy(_NOTE), _POINTERS

    monkeypatch.setattr(view.review_source, "load", read)
    monkeypatch.setattr(log_guide, "locate", locate)
    return _args(source, batch, _TICKET, "1"), guide, accesses


@pytest.mark.parametrize("number", [1, 2])
def test_single_entry_only_with_ascii_safe_json_and_original_coordinates(number, terminal, example):
    out, err = terminal
    argv, guide, reads = example
    before = guide.read_bytes()
    argv[-1] = str(number)
    _invoke(argv, out, err)
    lines = out.getvalue().splitlines()
    labels = ["[call=7 line=1 extra]", "[call=7 line=11 first]"] if number == 1 else ["[call=3 line=6 extra]"]
    assert lines == [
        f"{label} {json.dumps(text, ensure_ascii=True)}"
        for label, text in zip(labels, _POINTERS[number - 1], strict=True)
    ]
    assert all(c == "\n" or " " <= c <= "~" for c in out.getvalue())
    assert err.getvalue() == ""
    assert reads == [(Path(argv[0]), Path(argv[2]), _TICKET)]
    assert guide.read_bytes() == before


@pytest.mark.parametrize("text", ["0", "01", "-1", "+1", "1.0", " 1", "1\n", "1e2", "１", "١", "1_0", ""])
def test_invalid_number_rejected_before_any_source_access(text, example, terminal):
    argv, _, reads = example
    argv[-1] = text
    _reject(argv, *terminal)
    assert reads == []


@pytest.mark.parametrize("case", ["ticket", "bad_flag", "extra_entry", "extra_batch", "extra_ticket"])
def test_never_display_argument_values_or_use_duplicate_options(case, terminal, example):
    argv, _, reads = example
    if case == "ticket":
        argv[4] = "../" + _SECRET
    elif case == "bad_flag":
        argv.extend(["--" + _SECRET, _SECRET])
    else:
        argv.extend(["--" + case.removeprefix("extra_"), _SECRET])
    _reject(argv, *terminal)
    assert reads == []


def test_redirect_is_rejected_before_loading_a_source(example, terminal):
    argv, _, reads = example
    out = io.StringIO()
    _reject(argv, out, terminal[1])
    assert reads == []


def test_terminal_can_change_during_revalidation(monkeypatch, terminal, example):
    argv, _, reads = example
    checks = iter([True, False])
    monkeypatch.setattr(terminal[0], "isatty", lambda: next(checks))
    _reject(argv, *terminal)
    assert len(reads) == 1


@pytest.mark.parametrize(
    "damage",
    [
        "call",
        "visible_from",
        "lines",
        "first",
        "kind",
        "version",
        "unselected",
        "reorder",
        "extra",
        "missing",
    ],
)
def test_verify_entire_guide_including_exact_json_types(damage, terminal, example):
    argv, path, _ = example
    note = deepcopy(_NOTE)
    row = note["entries"][0]
    if damage == "call":
        row["call"] = 7.0
    elif damage == "visible_from":
        row["visible_from"] += 1
    elif damage == "lines":
        row["lines"][0] = True
    elif damage == "first":
        row["first"] = [11.0]
    elif damage == "kind":
        row["kind"] = "line"
    elif damage == "version":
        note["version"] = True
    elif damage == "unselected":
        note["entries"][1]["call"] += 1
    elif damage == "reorder":
        note["entries"].reverse()
    elif damage == "extra":
        note["private"] = _SECRET
    else:
        del row["lines"]
    _write(path, note)
    _reject(argv, *terminal)


def test_non_regular_file_cannot_reach_the_reader(example, terminal, monkeypatch):
    argv, path, _ = example
    checks = []
    regular = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda item: item != path and regular(item))
    monkeypatch.setattr(view.holmes_io, "read_response", lambda item: checks.append(item))
    _reject(argv, *terminal)
    assert not checks


@pytest.mark.parametrize("damage", ["absent", "directory", "bad_json", "duplicate", "root", "file", "ticket"])
def test_guide_must_be_a_regular_unique_object_without_linked_parents(damage, terminal, example, monkeypatch):
    argv, path, _ = example
    if damage == "absent":
        path.unlink()
    elif damage == "directory":
        path.unlink()
        path.mkdir()
    elif damage == "bad_json":
        path.write_text(_SECRET, encoding="utf8")
    elif damage == "duplicate":
        path.write_text('{"version": 1,' + json.dumps(_NOTE)[1:], encoding="utf8")
    else:
        linked = {"root": path.parents[2], "file": path, "ticket": path.parent}[damage]
        check = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == linked or check(p))
    _reject(argv, *terminal)


@pytest.mark.parametrize(
    "damage", ["unavailable", "missing", "short", "long", "type", "second", "outside", "fail"]
)
def test_validate_the_complete_pair_before_writing_a_single_character(damage, example, terminal, monkeypatch):
    argv, _, _ = example

    def locate(raw):
        if damage == "unavailable":
            return None
        if damage == "missing":
            return _NOTE, (_TEXT,)
        if damage == "short":
            return _NOTE, (_TEXT[:1], (_SECRET,))
        if damage == "long":
            return _NOTE, ((*_TEXT, _SECRET), (_SECRET,))
        if damage == "type":
            return _NOTE, list(_POINTERS)
        if damage == "second":
            return _NOTE, ((_TEXT[0], None), (_SECRET,))
        if damage == "fail":
            raise RuntimeError(_SECRET)
        return _NOTE, _POINTERS

    if damage == "outside":
        argv[-1] = "3"
    monkeypatch.setattr(log_guide, "locate", locate)
    _reject(argv, *terminal)


def test_reopen_selected_rows_from_a_complete_synthetic_batch(tmp_path, terminal):
    out, err = terminal
    source, batch = tmp_path / "incident.json", tmp_path / "review"
    rows = [*pair(), *(["tail"] * 11)]
    _write(source, investigation(rows))
    prepare(source, batch, log_guide=True)
    (ticket,) = json.loads((batch / "local" / "index.json").read_bytes())
    argv = _args(source, batch, ticket, "1")
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    _invoke(argv, out, err)
    assert out.getvalue().splitlines() == [
        f"[call=1 line={n} extra] " + json.dumps(json.dumps(row), ensure_ascii=True)
        for n, row in enumerate(rows[:2], 1)
    ]
    assert err.getvalue() == ""
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    out.seek(0)
    out.truncate()
    _write(source, investigation([*pair("different"), *(["tail"] * 11)]))
    _reject(argv, out, err)


def test_isolated_cli_has_help_but_refuses_piped_output(tmp_path):
    command = [sys.executable, "-B", "-I", "-S", str(_SCRIPT)]
    help_result = subprocess.run([*command, "--help"], capture_output=True, check=True)
    assert b"--entry" in help_result.stdout
    args = _args(tmp_path / _SECRET, tmp_path / "batch", _TICKET, "1")
    run = subprocess.run([*command, *args], capture_output=True, check=False)
    assert run.returncode == 2 and run.stdout == b""
    assert b"interactive terminal" in run.stderr and _SECRET.encode() not in run.stderr


@pytest.mark.parametrize("change", [{"first": [1, 11]}, {"lines": [11, 1]}, {"call": True}, {"first": [3]}])
def test_impossible_display_groups_are_rejected(change):
    assert view._render(_NOTE["entries"][0] | change, _TEXT) is None


def test_report_provides_the_exact_ticket_and_keeps_first_screen_partner(tmp_path, terminal):
    out, err = terminal
    source, batch = tmp_path / "trace.json", tmp_path / "review"
    rows = [*pair(), *(["filler"] * 9)]
    _write(source, investigation(rows))
    prepare(source, batch, log_guide=True)
    (ticket,) = json.loads((batch / "local" / "index.json").read_bytes())
    for path in [batch / "local" / ticket / "review.md", batch / "local" / "log_guide.md"]:
        markdown = path.read_text(encoding="utf8")
        assert (
            f'scripts/log_excerpt_view.py "$source" --batch "$review" --ticket {ticket} --entry 1' in markdown
        )
        assert str(tmp_path) not in markdown and "synthetic-id" not in markdown
    _invoke(_args(source, batch, ticket, "1"), out, err)
    assert out.getvalue().splitlines() == [
        "[call=1 line=1 extra] " + json.dumps(json.dumps(rows[0])),
        "[call=1 line=2 first] " + json.dumps(json.dumps(rows[1])),
    ]
    assert not err.getvalue()


@pytest.mark.parametrize("invalid", [None, "A" * 32, "a" * 31 + "$", "a" * 31 + "\n", "../" + "a" * 29])
def test_command_template_rejects_untrusted_ticket(invalid):
    with pytest.raises(ValueError):
        log_guide.instructions({}, invalid)
