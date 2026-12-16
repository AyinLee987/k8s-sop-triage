"""The private routing decision must not affect anonymous review or reconciliation."""

import json
import re
from types import SimpleNamespace

import pytest
from test_coach_experiment import _plain
from test_diagnosis_draft import answer, broken, early, example
from test_review_queue import _report

from scripts import trajectory_review as review


def _files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_only_add_the_private_queue_and_keep_every_other_file_identical(tmp_path, monkeypatch):
    src = tmp_path / "trace.json"
    uid = "1" * 32
    monkeypatch.setattr(review.uuid, "uuid4", lambda: SimpleNamespace(hex=uid))
    src.write_text(json.dumps(_plain()), encoding="utf8")
    first, second = tmp_path / "ordinary", tmp_path / "queue"
    old = review.prepare(src, first)
    assert review.prepare(src, second, review_queue=True) == old
    actual = _files(second)
    del actual["local/queue.md"], actual["local/queue.json"]
    assert actual == _files(first)
    with pytest.raises(FileExistsError):
        review.prepare(src, second, review_queue=True)


def test_review_queue_has_links_to_real_local_notes_and_no_raw_data(tmp_path, capsys):
    src = tmp_path / "test"
    src.mkdir()
    for i, item in enumerate(
        (
            _plain(),
            _report(answer(early())),
            _report(answer(broken())),
            _report(answer(json.dumps(example())) + "\nprivate-damage"),
            _report(answer(json.dumps(example()))),
        ),
        1,
    ):
        (src / f"FL{i:02d}-r1.json").write_text(json.dumps(item), encoding="utf8")
    dest = tmp_path / "review"
    assert review.main([str(src), "--out", str(dest), "--review-queue"]) == 0
    stdout = capsys.readouterr().out
    assert "FL01" not in stdout and "priority" not in stdout
    local = dest / "local"
    data = json.loads((local / "queue.json").read_bytes())
    note = (local / "queue.md").read_text(encoding="utf8")
    links = re.findall(r"\]\(([^)]+)\)", note)
    assert len(links) == 7
    for link in links:
        assert re.fullmatch(r"[0-9a-f]{32}/(review\.md|syntax\.json)", link) and (local / link).is_file()
    assert "分项" in note and "归档 #" in note
    assert data["priority"] == 3 and data["runs"] == 5
    assert [r["group"] for r in data["rows"]] == ["syntax", "syntax", "tools", "nonfinal", "none"]
    for value in ("private-damage", "tool_call_id", "CrashLoopBackOff", "app=my-demo", ".metadata.name"):
        assert value not in note + json.dumps(data, ensure_ascii=False)
    assert not any("queue" in p.name for p in (dest / "packets").iterdir())


def test_reconciliation_never_reuses_the_priority_flag(tmp_path):
    dest = tmp_path / "out"
    with pytest.raises(SystemExit):
        review.main(
            ["trace.json", "--out", str(dest), "--review-queue", "--batch", "batch", "--replies", "answers"]
        )
    with pytest.raises(TypeError):
        review.prepare(tmp_path, dest, review_queue=1)
    assert not dest.exists()
