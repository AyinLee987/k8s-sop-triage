"""A local receipt is not a second judgment or a copy of the agent's report."""

import json

import pytest
from test_alert_review import response

from scripts.trajectory_review import publish_incident
from triage.incident_receipt import markdown
from triage.reviewer import digest

LINK = "[复核首页](review/local/overview.md)"


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


@pytest.fixture
def published(tmp_path):
    rec = dict(response(), finished_at="now", incident="private-claim")
    write(tmp_path / "incident.json", rec)
    assert publish_incident(tmp_path) == "published"
    local = tmp_path / "review/local"
    index = json.loads((local / "index.json").read_bytes())
    (ticket,) = index
    return rec, local, index, ticket


def test_verified_snapshot_and_fixed_messages(published, tmp_path):
    rec, local, index, ticket = published
    assert index[ticket]["record_digest"] == digest(rec)
    packet = (tmp_path / f"review/packets/{ticket}.json").read_text(encoding="utf8")
    assert "pages_digest" not in packet and index[ticket]["pages_digest"] not in packet
    ready = markdown(tmp_path, rec, "published")
    assert LINK in ready and "不代表诊断正确" in ready
    assert "通过" not in ready
    for secret in ("PRIVATE", "private-claim", "cartservice", ticket, str(tmp_path)):
        assert secret not in ready
    assert (local / "overview.md").is_file()
    results = {
        markdown(tmp_path, rec, state) for state in ("exists", "skipped", "failed", "unrecognized-secret")
    }
    assert len(results) == 4
    assert not any("](" in msg or "secret" in msg for msg in results)


@pytest.mark.parametrize(
    "damage",
    [
        "wrong_expected",
        "different_incident",
        "ticket",
        "two",
        "raw",
        "source",
        "response_digest",
        "state",
        "no_index",
        "duplicate",
        "count_bool",
        "states_bool",
        "other_state",
        "unknown_state",
        "partial_page",
        "missing_page",
        "altered_overview",
        "altered_review",
        "unrelated_overview",
        "wrong_summary",
        "bad_ticket",
    ],
)
def test_invalid_publication_cannot_suggest_a_link(published, tmp_path, damage):
    rec, local, index, ticket = published
    entry = index[ticket]
    meta = local / "summary.json"
    summary = json.loads(meta.read_bytes())
    overview = local / "overview.md"
    full = local / ticket / "review.md"
    if damage == "wrong_expected":
        rec["finished_at"] = "different"
    elif damage == "different_incident":
        write(tmp_path / "incident.json", {**rec, "finished_at": "changed"})
    elif damage == "ticket":
        index["f" * 32] = index.pop(ticket)
    elif damage == "two":
        index["a" * 32] = entry
    elif damage == "raw":
        entry["record_digest"] = "0" * 64
    elif damage == "source":
        entry["source"] = "trace.json"
    elif damage == "response_digest":
        entry["record_digest"] = entry["digest"]
    elif damage == "state":
        entry["state"] = "record_only"
    elif damage == "no_index":
        index = {}
    elif damage == "count_bool":
        summary["runs"] = True
    elif damage == "states_bool":
        summary["states"][entry["state"]] = True
    elif damage == "other_state":
        summary["states"] = {"review": 1}
    elif damage == "unknown_state":
        entry["state"] = "other"
        summary["states"] = {"other": 1}
    elif damage == "partial_page":
        full.write_bytes(b"")
    elif damage == "missing_page":
        overview.unlink()
    elif damage == "altered_overview":
        overview.write_bytes(overview.read_bytes() + b"\nPRIVATE")
    elif damage == "altered_review":
        full.write_bytes(full.read_bytes() + b"\nPRIVATE")
    elif damage == "unrelated_overview":
        overview.write_text("unrelated", encoding="utf8")
        entry["pages_digest"] = digest(["unrelated", full.read_text(encoding="utf8")])
    elif damage == "wrong_summary":
        summary["runs"] = 0
    elif damage == "bad_ticket":
        index["../outside"] = index.pop(ticket)
    write(meta, summary)
    write(local / "index.json", index)
    if damage == "duplicate":
        meta.write_bytes(b'{"runs":1,"runs":1}')
    result = markdown(tmp_path, rec, "published")
    assert "无法核对" in result and "](" not in result and "PRIVATE" not in result


@pytest.mark.parametrize("section", ["local", "ticket", "file"])
def test_same_content_via_link_is_not_the_publication(published, tmp_path, section, monkeypatch):
    rec, local, _, ticket = published
    path = {"local": local, "ticket": local / ticket, "file": local / "overview.md"}[section]
    other = tmp_path / "elsewhere"
    path.rename(other)
    try:
        path.symlink_to(other, target_is_directory=other.is_dir())
    except OSError:
        # Unprivileged Windows runners cannot always create symlinks.
        other.rename(path)
        original = type(path).is_symlink
        monkeypatch.setattr(type(path), "is_symlink", lambda self: self == path or original(self))
    assert LINK not in markdown(tmp_path, rec, "published")


def test_standalone_batch_named_incident_does_not_issue_a_publication_receipt(tmp_path):
    from scripts.trajectory_review import prepare

    rec = dict(response(), finished_at="now")
    incident = tmp_path / "incident.json"
    write(incident, rec)
    prepare(incident, tmp_path / "review")
    index = json.loads((tmp_path / "review/local/index.json").read_bytes())
    (entry,) = index.values()
    assert "pages_digest" not in entry
    assert LINK not in markdown(tmp_path, rec, "published")


def test_substituting_consistent_status_files_does_not_replace_the_publication(published, tmp_path):
    rec, local, index, ticket = published
    index[ticket]["state"] = "abstain"
    write(local / "index.json", index)
    write(local / "summary.json", {"runs": 1, "states": {"abstain": 1}})
    assert LINK not in markdown(tmp_path, rec, "published")


def test_abstaining_review_is_published_without_a_pass_claim(tmp_path):
    rec = dict(response(), finished_at="now", conversation_history=[])
    write(tmp_path / "incident.json", rec)
    assert publish_incident(tmp_path) == "published"
    note = markdown(tmp_path, rec, "published")
    assert LINK in note and "暂缓" in note and "通过" not in note


def test_redirected_directory_attribute_is_rejected(published, tmp_path, monkeypatch):
    import stat
    from types import SimpleNamespace

    rec, local, _, _ = published
    lstat = type(local).lstat

    def emulate(path):
        if path == local:
            return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
        return lstat(path)

    monkeypatch.setattr(type(local), "lstat", emulate)
    assert LINK not in markdown(tmp_path, rec, "published")
