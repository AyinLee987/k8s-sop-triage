"""Synthetic temporary review batches only. No previously saved investigation."""

import json
from pathlib import Path

import pytest

from scripts.review_source import load
from scripts.trajectory_review import prepare
from triage.reviewer import digest, packet
from triage.trajectory import review

_TICKET = "a123" * 8
_SECRET = "private-name-and-value"
_ERROR = "cannot verify local review source"


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")


def _record(content=_SECRET):
    answer = '{"root_causes":[]}'
    return {
        "messages": [
            {"role": "user", "content": content},
            {"role": "assistant", "content": answer},
        ],
        "tool_calls": [],
        "result": answer,
    }


def _entry(source, raw):
    return {
        "source": source.name,
        "record_digest": digest(raw),
        "digest": packet(review(raw), _TICKET)["digest"],
    }


def _batch(tmp_path, name="FL01-r1.json"):
    source = tmp_path / _SECRET / name
    source.parent.mkdir()
    raw = _record()
    _write(source, raw)
    batch = tmp_path / "batch"
    index = batch / "local" / "index.json"
    index.parent.mkdir(parents=True)
    _write(index, {_TICKET: _entry(source, raw)})
    return source, batch, index


def _reject(source, batch, ticket=_TICKET):
    with pytest.raises(ValueError) as failure:
        load(source, batch, ticket)
    assert failure.value.args == (_ERROR,)
    assert failure.value.__context__ is failure.value.__cause__ is None
    assert _SECRET not in repr(failure.value)


@pytest.mark.parametrize("name", ["FL09-r2.json", "incident.json", "trace.json"])
def test_uses_real_preparation_and_only_reopens_the_local_source(tmp_path, name):
    source = tmp_path / name
    raw = _record()
    _write(source, raw)
    batch = tmp_path / "new"
    prepare(source, batch, log_handoff=True)
    index = json.loads((batch / "local" / "index.json").read_bytes())
    (ticket,) = index
    before = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}
    assert load(source, batch, ticket) == raw
    assert before == {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}


def test_directory_ignores_unselected_contents_and_packets(tmp_path):
    source, batch, _ = _batch(tmp_path)
    for name in ("FL02-r3.json", "incident.json", "trace.json", "unknown.json"):
        (source.parent / name).write_text(_SECRET, encoding="utf8")
    assert load(source.parent, batch, _TICKET) == _record()
    _reject(source.parent / "FL02-r3.json", batch)


def test_trace_is_valid_only_as_an_explicit_file(tmp_path):
    source, batch, _ = _batch(tmp_path, "trace.json")
    assert load(source, batch, _TICKET) == _record()
    _reject(source.parent, batch)
    _write(source.parent / "incident.json", _record())
    _reject(source.parent, batch)


@pytest.mark.parametrize("name", ["other.json", "FL1.json", "incident.json.txt", "trace.1.json"])
def test_wrong_file_type_fails_even_if_all_digests_match(tmp_path, name):
    source, batch, _ = _batch(tmp_path, name)
    _reject(source, batch)
    _reject(source.parent, batch)


class _Token(str):
    pass


@pytest.mark.parametrize(
    "ticket",
    [
        _Token(_TICKET),
        _TICKET.upper(),
        _TICKET + "\n",
        _TICKET[:-1],
        "g" * 32,
        "../" + _SECRET,
        "..\\" + _SECRET,
        _TICKET + ".json",
        None,
        True,
        0,
        [_TICKET],
        _TICKET.encode("ascii"),
    ],
)
def test_invalid_ticket_is_rejected_before_opening_any_index(tmp_path, monkeypatch, ticket):
    source, batch, _ = _batch(tmp_path)
    accesses = []
    monkeypatch.setattr(Path, "read_bytes", lambda path: accesses.append(path))
    _reject(source, batch, ticket)
    assert accesses == []


@pytest.mark.parametrize("which", ["source", "batch"])
def test_only_path_arguments_are_accepted(tmp_path, which):
    source, batch, _ = _batch(tmp_path)
    _reject(str(source) if which == "source" else source, str(batch) if which == "batch" else batch)


@pytest.mark.parametrize("which", ["raw", "digest", "record_digest", "changed_ticket", "missing_ticket"])
def test_record_and_screening_packet_are_independent_checks(tmp_path, which):
    source, batch, index = _batch(tmp_path)
    ticket = _TICKET
    if which == "raw":
        # An irrelevant raw change keeps the anonymous packet unchanged.
        changed = {**_record(), "private_annotation": _SECRET}
        assert review(changed) == review(_record())
        _write(source, changed)
    elif which in ("digest", "record_digest"):
        entry = _entry(source, _record())
        entry[which] = "0" * 64
        _write(index, {_TICKET: entry})
    else:
        ticket = "b" * 32
        if which == "changed_ticket":
            _write(index, {ticket: _entry(source, _record())})
    _reject(source, batch, ticket)


@pytest.mark.parametrize("bad", ["../incident.json", "..\\incident.json", "absolute", None, True, []])
def test_index_is_never_allowed_to_choose_an_arbitrary_path(tmp_path, monkeypatch, bad):
    source, batch, index = _batch(tmp_path)
    outside = tmp_path / "incident.json"
    _write(outside, _record())
    entry = _entry(source, _record())
    entry["source"] = str(outside) if bad == "absolute" else bad
    _write(index, {_TICKET: entry})
    read = Path.read_bytes
    seen = []

    def observe(path):
        seen.append(path)
        return read(path)

    monkeypatch.setattr(Path, "read_bytes", observe)
    _reject(source.parent, batch)
    assert seen == [index]


@pytest.mark.parametrize("which", ["source", "index"])
@pytest.mark.parametrize("damage", ["missing", "directory", "wrong_shape", "duplicate", "bad_bytes"])
def test_filesystem_and_parser_failures_share_a_private_error(tmp_path, which, damage, capsys):
    source, batch, index = _batch(tmp_path)
    path = source if which == "source" else index
    if damage in ("missing", "directory"):
        path.unlink()
        if damage == "directory":
            path.mkdir()
    elif damage == "wrong_shape":
        _write(path, [_SECRET])
    elif damage == "duplicate":
        path.write_text('{"a":0,"a":1}', encoding="utf8")
    else:
        path.write_bytes(b"\xff" + _SECRET.encode())
    _reject(source, batch)
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("which", ["source", "folder", "index", "local", "batch", "other_candidate"])
def test_links_are_rejected_even_when_the_target_would_verify(tmp_path, monkeypatch, which):
    source, batch, index = _batch(tmp_path)
    other = source.parent / "FL02-r1.json"
    _write(other, _record())
    path = {
        "source": source,
        "folder": source.parent,
        "index": index,
        "local": index.parent,
        "batch": batch,
        "other_candidate": other,
    }[which]
    target = path.with_name("real-" + path.name)
    path.rename(target)
    try:
        path.symlink_to(target, target_is_directory=target.is_dir())
    except (OSError, NotImplementedError):
        # Windows without symlink privileges still exercises the guard.
        target.rename(path)
        check = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == path or check(p))
    _reject(source.parent, batch)
    if which != "other_candidate":
        _reject(source, batch)
