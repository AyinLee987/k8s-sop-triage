"""Bind the exact parsed bytes of a synthetic legacy cohort, even with no blind answer digest."""

import json
from hashlib import sha256
from pathlib import Path

import pytest
from test_coach_coverage_archive import archive  # noqa: F401

from scripts import review_queue_audit as audit


@pytest.fixture
def snapshot(archive, tmp_path, monkeypatch):  # noqa: F811
    key_path = tmp_path / "blind_key.json"
    key = json.loads(key_path.read_bytes())
    batch = tmp_path / "results" / "holmes_batch" / "v4-learn-S0"
    batch.mkdir(parents=True)
    index = batch / "runs.jsonl"
    with index.open("wb") as stream:
        for link in key.values():
            del link["answer_sha256"]
            record = {
                "scenario": "FL02",
                "repeat": link["repeat"],
                "cluster": link["cluster"],
                "answer_file": link["answer_file"],
                "exit": 0,
                "total_tokens": 77,
                "finish_reason": "stop",
            }
            stream.write(json.dumps(record).encode() + b"\r\n")
    key_path.write_bytes(json.dumps(key).encode())
    grade = tmp_path / "grades_final.json"
    grade.write_bytes(b"\xef\xbb\xbf" + grade.read_bytes())
    files = [*(tmp_path / n for n in archive), index, key_path, grade]
    root = {p.name: sha256(p.read_bytes()).hexdigest() for p in files}
    digest = sha256(json.dumps(root, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    monkeypatch.setattr(audit, "_MANIFEST", digest)
    monkeypatch.setattr(audit.compare_grades, "REPO", tmp_path)
    monkeypatch.setattr(audit.trajectory_cost, "audit", lambda _: ({"total_tokens": 77}, []))
    return files


def test_snapshot_uses_the_same_reads_as_the_analysis(snapshot, monkeypatch, capsys):
    old = audit.collect()
    assert old["source_digests_checked"] == 0
    reads = []
    original = Path.open

    def check(path, *args, **kwargs):
        if path in snapshot:
            reads.append(path)
            assert reads.count(path) == 1
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", check)
    audit.main(["--verify-snapshot"])
    report = json.loads(capsys.readouterr().out)
    binding = report.pop("snapshot")
    assert binding["files"] == len(snapshot) == 6 and binding["manifest_sha256"] == audit._MANIFEST
    assert set(reads) == set(snapshot)
    assert report == old


@pytest.mark.parametrize("position", range(6))
def test_valid_json_with_changed_bytes_keeps_counts_but_fails_snapshot(snapshot, position, capsys):
    with snapshot[position].open("ab") as f:
        f.write(b"\n")
    assert audit.collect()["all"]["runs"] == 3
    with pytest.raises(SystemExit):
        audit.main(["--verify-snapshot"])
    messages = capsys.readouterr()
    assert not messages.out and "private" not in messages.err and "FL02" not in messages.err


def test_same_inventory_cannot_mask_two_changed_answers(snapshot):
    one, two = snapshot[:2]
    a, b = one.read_bytes(), two.read_bytes()
    one.write_bytes(b)
    two.write_bytes(a)
    with pytest.raises(ValueError):
        audit.collect(verify_snapshot=True)


def test_duplicate_basenames_cannot_replace_the_observed_digest(snapshot):
    with pytest.raises(ValueError):
        audit.compare_grades.load(snapshot[-1], fingerprints={"blind_key.json": "old"})
