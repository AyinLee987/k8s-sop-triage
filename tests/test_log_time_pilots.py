"""Pilot tools must be frozen before decoding. Conflicts stay in the total."""

import json
from hashlib import sha256

import log_time_pilots as pilot
import pytest
from test_log_end_time import _failure


def test_only_tools_and_roles_enter_the_pilot_review():
    raw = _failure()
    marker = "PRIVATE_PROMPT_SENTINEL"
    raw["messages"][0]["content"] = raw["messages"][-1]["content"] = marker
    raw["messages"][2]["reasoning_content"] = marker
    raw["prompt"] = raw["result"] = marker
    body = json.dumps(raw, indent=1).encode()
    messages, calls = pilot._tools(body)
    assert marker not in repr((messages, calls))
    assert messages[0] == {"role": "system"}
    assert set(messages[2]) == {"role", "tool_calls"}
    assert messages[-1] == {"role": "assistant"}
    assert pilot._tools(body.replace(b"\n", b"\r\n")) == (messages, calls)
    with pytest.raises(ValueError):
        pilot._tools(body + b'\n "messages": [\n')


@pytest.mark.parametrize("corrupt", ["last_file", "changed_after_digest", "duplicate"])
def test_whole_batch_and_second_read_must_match_before_review(tmp_path, monkeypatch, corrupt):
    paths, digest = [], sha256()
    for n in range(38):
        path = tmp_path / f"{n}.json"
        raw = str(n).encode()
        path.write_bytes(raw)
        paths.append(("test", path))
        digest.update(f"test/{path.name}".encode() + b"\0" + sha256(raw).digest())
    monkeypatch.setattr(pilot, "_paths", lambda: paths)
    monkeypatch.setattr(pilot, "_MANIFEST", digest.hexdigest())
    if corrupt == "last_file":
        path.write_bytes(b"changed")
    elif corrupt == "duplicate":
        paths[-1] = paths[0]
    batch = pilot._verified()
    if corrupt == "changed_after_digest":
        assert next(batch) == ("test", b"0")
        paths[1][1].write_bytes(b"changed")
    with pytest.raises(ValueError):
        next(batch)


def test_disagreement_counts_as_unverified_even_when_the_pending_warning_matched():
    raw = _failure()
    raw["tool_calls"][1]["result"]["params"]["end_time"] = None
    messages, calls = pilot._tools(json.dumps(raw, indent=1).encode())
    rows = list(pilot._rows(messages, calls))
    summary = pilot._empty()
    pilot._count(summary, rows)
    assert summary["logs"] == 2 and summary["covered"] == 0
    target = summary["by_bounds"]["end_only"]
    assert target["calls"] == target["literal_end_time"] == target["unverified"] == 1
    assert target["null_time_error"] == 0
