"""Small synthetic submission checks. No pilot files or model sessions."""

import hashlib
import json

import pytest

from scripts import pilot_qualifier_inputs as pilot


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _calls():
    return [
        {"n": 1, "at": 0.1, "op": "logs example"},
        {"n": 2, "at": 0.3, "op": "logs example"},
        {"n": 3, "at": 0.4, "op": "status", "digest": "a" * 64},
    ]


def test_failed_ops_still_count_as_repeated_queries():
    stats, repeats = pilot._counts(_calls(), 2.18)
    assert stats == {"queries": 3, "logs": 2, "errors": 2, "unique": 1, "elapsed": 2.2}
    assert repeats == 1


@pytest.mark.parametrize(
    "change", [{"at": 0.05}, {"at": 9.1}, {"n": 3}, {"digest": ""}]
)
def test_inconsistent_call_history(change):
    calls = _calls()
    calls[1].update(change)
    with pytest.raises(ValueError):
        pilot._counts(calls, 2.18)


def test_ticket_checks_full_digest_and_public_counts(tmp_path, monkeypatch):
    ticket = "模拟 10 秒内 42 个请求"
    monkeypatch.setattr(pilot, "read_ticket", lambda _: ticket)
    digest = _sha(ticket.encode())
    assert pilot._ticket(tmp_path, 10, 42, digest) == ticket
    for args in [(11, 42, digest), (10, 0, digest), (10, 42, "0" * 64)]:
        with pytest.raises(ValueError):
            pilot._ticket(tmp_path, *args)


def test_matched_receipt_required_even_after_local_receipt_replacement(
    tmp_path, monkeypatch
):
    (tmp_path / "opened").write_text("1")
    (tmp_path / "end").write_text("3.18")
    for c in _calls():
        (tmp_path / f"{c['n']:02d}.json").write_text(json.dumps(c))
    roots = [
        {"object": "alpha", "role": "primary"},
        {"object": "beta", "role": "secondary"},
    ]
    text = "sol testid\n```json\n" + json.dumps({"root_causes": roots}) + "\n```"
    (tmp_path / "answer.md").write_bytes(text.encode())
    digest = _sha(text.encode())
    (tmp_path / "receipt").write_text(digest)
    monkeypatch.setattr(
        pilot, "_REPORTS", {("sample", "sol"): (3, 2, 1, 2, 2.2, 2, digest)}
    )
    entry, _ = pilot._counts(_calls(), 2.18)
    args = tmp_path, entry, "sample", "incident", {"testid"}
    author, paper, start = pilot._paper(*args)
    assert start == 1 and author == "sol"
    assert paper["secondary"] == {"2": roots[1]}
    assert "sol" not in paper["report"] and "testid" not in paper["report"]
    altered = ("different\n" + text).encode()
    (tmp_path / "answer.md").write_bytes(altered)
    with pytest.raises(ValueError, match="receipt"):
        pilot._paper(*args)
    (tmp_path / "receipt").write_text(_sha(altered))
    with pytest.raises(ValueError, match="unique public pilot"):
        pilot._paper(*args)
