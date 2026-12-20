"""Exercise receiver publication and gate separation. No paid calls, credentials or cluster."""

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from test_alert_receiver import alert, ar, resolved
from test_alert_review import receiver
from test_incident_receipt import LINK

from scripts import trajectory_review as batch

ENTRY = re.compile(r"\[查看本次回执\]\((review-[a-f0-9]{32}\.md)\)")
PRIVATE = "local-only-upstream-error"


def locator(folder):
    page = (folder / "report.md").read_text(encoding="utf8")
    match = ENTRY.search(page)
    assert match and page.count(match[0]) == 1
    assert page.index(match[0]) < page.index("集群")
    assert "复核状态未确认" in page
    return folder / match[1]


def send(rx):
    status, name = rx.handle({"alerts": [alert()]}, inline=True)
    assert status == "start"
    return rx.out / name


def test_disabled_and_published_are_identical_in_diagnosis_and_billing(tmp_path):
    outputs = []
    for enabled in (False, True):
        calls = []
        rx = receiver(tmp_path / str(enabled), calls, enabled=enabled)
        folder = send(rx)
        assert calls == [True]
        raw = (folder / "incident.json").read_bytes()
        report = (folder / "report.md").read_text(encoding="utf8")
        assert "review_status" not in json.loads(raw)
        outputs.append((raw, rx.events.read_bytes()))
        if not enabled:
            assert report == ar.render_report(json.loads(raw))
            assert not list(folder.glob("review*"))
        else:
            path = locator(folder)
            assert LINK in path.read_text(encoding="utf8")
            assert report == ar.render_report(json.loads(raw), receipt=path.name)
            assert (folder / "review/local/overview.md").is_file()
    assert outputs[0] == outputs[1]


@pytest.mark.parametrize(
    ("mode", "word"),
    [
        ("exists", "已有"),
        ("skipped", "未生成"),
        ("failed", "未能发布"),
        ("unconfirmed", "无法核对"),
        ("missing", "无法核对"),
        ("changed", "无法核对"),
    ],
)
def test_only_a_verified_publication_can_recommend_navigation(mode, word, tmp_path, monkeypatch, capsys):
    calls = []
    rx = receiver(tmp_path, calls)
    original = batch.publish_incident
    snapshots = []

    def publish(folder):
        assert rx.gate.running is None and rx.events_since()[-1]["event"] == "finish"
        assert not locator(folder).exists()
        snapshots.append((folder / "report.md").read_bytes())
        if mode == "exists":
            assert original(folder) == "published"
            return original(folder)
        if mode == "skipped":
            return "skipped"
        if mode == "failed":
            raise OSError(PRIVATE)
        if mode == "unconfirmed":
            return "published"
        assert original(folder) == "published"
        overview = folder / "review/local/overview.md"
        if mode == "missing":
            overview.unlink()
        else:
            overview.write_bytes(overview.read_bytes() + PRIVATE.encode())
        return "published"

    monkeypatch.setattr(batch, "publish_incident", publish)
    folder = send(rx)
    assert snapshots == [(folder / "report.md").read_bytes()]
    msg = locator(folder).read_text(encoding="utf8")
    assert word in msg and "](" not in msg
    assert rx.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert calls == [True]
    stdout, stderr = capsys.readouterr()
    assert all(s not in msg + stdout + stderr for s in (PRIVATE, "PRIVATE", "local/overview", str(folder)))


@pytest.mark.parametrize("mode", ["record", "chat_error", "off"])
def test_no_receipt_for_non_reviewed_diagnoses(tmp_path, mode):
    calls = []
    rx = receiver(tmp_path, calls, enabled=mode != "off", record_only=mode == "record")
    if mode == "chat_error":
        rx.chat = lambda *_: None
    folder = send(rx)
    assert not list(folder.glob("review*"))
    assert "离线复核" not in (folder / "report.md").read_text(encoding="utf8")


def test_failed_receipt_write_does_not_poison_receiver(tmp_path, monkeypatch, capsys):
    rx = receiver(tmp_path, [])
    original = ar._write_file

    def fail(path, data):
        if path.name.startswith("review-"):
            raise OSError(PRIVATE)
        original(path, data)

    monkeypatch.setattr(ar, "_write_file", fail)
    folder = send(rx)
    assert not locator(folder).exists()
    assert (folder / "review/local/overview.md").is_file()
    assert not rx.journal_failed and rx.events_since()[-1]["error"] is None
    assert rx.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert PRIVATE not in capsys.readouterr().err


def test_unfinished_review_cannot_block_or_receive_another_receipt(tmp_path, monkeypatch):
    calls = []
    rx = receiver(tmp_path, calls)
    rx.gate.quiet_s = 0
    entered, release = threading.Event(), threading.Event()
    original = batch.publish_incident

    def publish(folder):
        if not entered.is_set():
            entered.set()
            release.wait(10)
            return "skipped"
        return original(folder)

    monkeypatch.setattr(batch, "publish_incident", publish)
    with ThreadPoolExecutor(1) as pool:
        job = pool.submit(send, rx)
        try:
            assert entered.wait(5)
            first = tmp_path / rx.events_since()[-1]["incident"]
            path = locator(first)
            assert not path.exists() and not rx.gate.running
            rx.handle({"alerts": [resolved(alert(), ar.utc(rx.clock()))]}, inline=True)
            decision, second = rx.handle({"alerts": [alert(fp="other")]}, inline=True)
            assert decision == "start" and first != tmp_path / second
            receipt = locator(tmp_path / second)
            assert receipt.name != path.name
            assert LINK in receipt.read_text(encoding="utf8")
            assert not path.exists()
        finally:
            release.set()
        assert job.result() == first
    assert "未生成" in path.read_text(encoding="utf8")
    assert calls == [True, True]
    assert [e["event"] for e in rx.events_since()] == ["start", "finish", "resolved", "start", "finish"]


def test_worker_interruption_after_finish_survives_restart_without_reinvestigation(tmp_path, monkeypatch):
    calls = []
    rx = receiver(tmp_path, calls)

    def stop(_):
        raise SystemExit

    monkeypatch.setattr(batch, "publish_incident", stop)
    with pytest.raises(SystemExit):
        send(rx)
    last = rx.events_since()[-1]
    assert last["event"] == "finish"
    folder = tmp_path / last["incident"]
    locator_before = locator(folder)
    assert not locator_before.exists()
    restarted = receiver(tmp_path, calls)
    assert restarted.handle({"alerts": [alert()]}, inline=True)[0] == "skip"
    assert locator(folder) == locator_before and not locator_before.exists()
    assert calls == [True]


def test_reused_folder_never_claims_an_old_review_or_receipt(tmp_path):
    rx = receiver(tmp_path, [])
    folder = send(rx)

    def contents():
        return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*") if p.is_file()}

    original = contents()
    assert LINK in locator(folder).read_text(encoding="utf8")
    # Simulate a retained folder after a journal rotation, with another occupied suffix.
    rx.events.rename(tmp_path / "previous.jsonl")
    old_file = folder.with_name(folder.name + "-2")
    old_file.write_bytes(b"existing")
    second = receiver(tmp_path, [])
    current = send(second)
    assert current.name == folder.name + "-3" and contents() == original
    assert old_file.read_bytes() == b"existing"
    assert LINK in locator(current).read_text(encoding="utf8")
    assert second.events_since()[-1]["incident"] == current.name
