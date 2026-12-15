"""Only synthetic reflection messages and temporary files."""

import json
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

from triage.reflection_input import external_reply, parse_changes

SID = "demo_01"
SYSTEM = "规则\nsecond line"
USER = "示例 material "
PROMPT = f"{SYSTEM}\n\n{USER}\n".encode()
REPLY = '{"lesson":"synthetic", "changes":[]}'


def exchange(folder):
    return external_reply(folder, SID, SYSTEM, USER)


def paths(folder):
    return folder / f"{SID}.prompt.md", folder / f"{SID}.response.json"


def test_prepare_resume_and_parse_exact_prompt_with_both_newline_styles(tmp_path):
    folder = tmp_path / "nested" / "exchange"
    prompt, reply = paths(folder)
    assert exchange(folder) is None
    assert prompt.read_bytes() == PROMPT and not reply.exists()
    windows = PROMPT.replace(b"\n", b"\r\n")
    prompt.write_bytes(windows)
    assert exchange(folder) is None and prompt.read_bytes() == windows
    content = f"```JSON\r\n{REPLY}\r\n```"
    reply.write_bytes((content + "\r\n").encode())
    text = exchange(folder)
    assert text == content and parse_changes(text) == json.loads(REPLY)
    assert prompt.read_bytes() == windows
    assert external_reply(folder, SID, SYSTEM.replace("\n", "\r\n"), USER) == text


@pytest.mark.parametrize("has_reply", [False, True])
@pytest.mark.parametrize("saved", [
    PROMPT.replace(b"second", b"previous"),
    PROMPT.replace(b"material ", b"material"),
    PROMPT.rstrip(b"\n"),
    PROMPT.replace(b"\n", b"\r"),
    b"\xef\xbb\xbf" + PROMPT,
    b"\xff",
])
def test_stale_prompt_is_never_overwritten_or_used(tmp_path, saved, has_reply):
    prompt, reply = paths(tmp_path)
    prompt.write_bytes(saved)
    if has_reply:
        reply.write_bytes(REPLY.encode())
    with pytest.raises(ValueError) as exc:
        exchange(tmp_path)
    assert all(s not in str(exc.value) for s in (USER, "second", "previous", "synthetic"))
    assert prompt.read_bytes() == saved and reply.exists() == has_reply


def test_orphan_reply_cannot_be_retroactively_bound(tmp_path):
    prompt, reply = paths(tmp_path)
    reply.write_bytes(REPLY.encode())
    with pytest.raises(ValueError):
        exchange(tmp_path)
    assert not prompt.exists() and reply.read_bytes() == REPLY.encode()


def test_invalid_utf8_reply_is_not_a_waiting_state(tmp_path):
    prompt, reply = paths(tmp_path)
    prompt.write_bytes(PROMPT)
    reply.write_bytes(b"\xff")
    with pytest.raises(ValueError, match="UTF-8"):
        exchange(tmp_path)


def test_changes_validate_shape_and_leave_operations_for_apply():
    data = {"changes": [{"op": "unknown", "text": "literal ``` and {braces}"}, {}]}
    assert parse_changes(json.dumps(data)) == data
    assert parse_changes('{"changes":[], "lesson":null}') == {"changes": [], "lesson": None}
    assert parse_changes(f" \n```json\n{REPLY}\n```\t") == json.loads(REPLY)


@pytest.mark.parametrize("bad", [
    "", "[]", "null", "{}", '{"changes":null}', '{"changes":{}}', '{"changes":[{},1]}',
    '{"changes":[],"lesson":[]}', '{"changes":[],"error":"synthetic"}',
    '{"changes":[{}],"changes":[]}', r'{"changes":[{"op":"add","\u006fp":"remove"}]}',
    '{"changes":[{"value":NaN}]}', '{"changes":[{"value":1e999}]}', r'{"changes":[],"lesson":"\ud800"}',
    f"prefix {REPLY}", f"{REPLY} suffix", REPLY + "\n" + REPLY,
    f"```json\n{REPLY}", f"```\n{REPLY}\n```", f"```jsonc\n{REPLY}\n```",
    f"```json {REPLY}\n```", f"```json\n{REPLY}```", f"```json\n{REPLY}\n````",
    f"```json\n{REPLY}\n```\nextra", f"```json\n{REPLY}\n```\n```json\n{REPLY}\n```",
])
def test_invalid_model_format_rejected_also_in_external_mode(tmp_path, bad):
    prompt, reply = paths(tmp_path)
    prompt.write_bytes(PROMPT)
    reply.write_bytes(bad.encode())
    for fn, argument in ((parse_changes, bad), (exchange, tmp_path)):
        with pytest.raises(ValueError) as exc:
            fn(argument)
        assert "synthetic" not in str(exc.value)
    assert reply.read_bytes() == bad.encode()


@pytest.mark.parametrize("sid", ["", ".", "../other", r"sub\other", "a:b", "NUL", "LPT1", "demo\n"])
def test_only_unambiguous_basename_ids(tmp_path, sid):
    with pytest.raises(ValueError):
        external_reply(tmp_path / "new", sid, SYSTEM, USER)
    assert not (tmp_path / "new").exists()


@pytest.mark.parametrize("slot", [0, 1])
def test_reject_directories_and_hardlinked_files(tmp_path, slot):
    prompt, reply = paths(tmp_path)
    if slot:
        prompt.write_bytes(PROMPT)
    target = (prompt, reply)[slot]
    target.mkdir()
    with pytest.raises(ValueError):
        exchange(tmp_path)
    target.rmdir()
    source = tmp_path / "aliased"
    source.write_bytes(REPLY.encode() if slot else PROMPT)
    target.hardlink_to(source)
    with pytest.raises(ValueError):
        exchange(tmp_path)


@pytest.mark.parametrize("slot", ["ancestor", "folder", "prompt", "reply"])
@pytest.mark.parametrize("junction", [False, True])
def test_reject_links_even_without_platform_symlink_privileges(tmp_path, monkeypatch, slot, junction):
    folder = tmp_path / "folder"
    folder.mkdir()
    prompt, reply = paths(folder)
    prompt.write_bytes(PROMPT)
    reply.write_bytes(REPLY.encode())
    linked = {"ancestor": tmp_path, "folder": folder, "prompt": prompt, "reply": reply}[slot]
    original = Path.lstat

    def metadata(path):
        info = original(path)
        if path != linked:
            return info
        return SimpleNamespace(
            st_mode=info.st_mode if junction else stat.S_IFLNK,
            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT if junction else 0,
        )

    monkeypatch.setattr(Path, "lstat", metadata)
    with pytest.raises(ValueError):
        exchange(folder)


def test_exclusive_prompt_creation_and_redacted_io_errors(tmp_path, monkeypatch):
    prompt, _ = paths(tmp_path)
    original = Path.open

    def competing_writer(path, mode, *args, **kwargs):
        if path == prompt and mode == "xb":
            with original(path, "xb") as handle:
                handle.write(b"competing draft")
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", competing_writer)
    with pytest.raises(OSError) as exc:
        exchange(tmp_path)
    assert str(tmp_path) not in str(exc.value)
    assert prompt.read_bytes() == b"competing draft"
