"""Token accounting with synthetic dispatches and temporary indexes only."""

import json
import sys
from contextlib import contextmanager

import pytest

from scripts import holmes_batch as batch
from triage.batch_journal import Journal


def row(total_tokens, **changes):
    return {
        "scenario": "X",
        "repeat": 1,
        "grade": {"auto_correct": False},
        "wall_s": 1,
        "tool_calls": 0,
        "num_llm_calls": None,
        "total_tokens": total_tokens,
        **changes,
    }


@pytest.fixture
def lab(tmp_path, monkeypatch):
    out = tmp_path / "results/holmes_batch/unit"
    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setenv("LLM_MODEL", "test")
    monkeypatch.setenv("ADMIN_CONTEXT", "sandbox")
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": "X", "answer": {}}])
    monkeypatch.setattr(batch, "grade", lambda *_: {"auto_correct": False})
    publish, usage = Journal.publishing, Journal.usage_snapshot
    locked = False

    @contextmanager
    def publishing(self):
        nonlocal locked
        with publish(self):
            locked = True
            try:
                yield
            finally:
                locked = False

    def snapshot(self, runs):
        assert locked
        return usage(self, runs)

    def launch(*args, reply=None):
        def run(sid, path, *_, **kwargs):
            assert not locked and sid == "X"
            if reply is None:
                pytest.fail("unexpected pilot")
            if reply == "interrupted":
                raise KeyboardInterrupt
            path.write_text('{"result":"synthetic"}', encoding="utf8")
            return {"scenario": sid, "wall_s": 1, "tool_calls": 0, "exit": 0, **reply}

        monkeypatch.setattr(batch, "run_one", run)
        base = ["batch", "--scenarios", "X", "--tag", "unit", "--repeats", "1"]
        monkeypatch.setattr(sys, "argv", base + list(args))
        return batch.main()

    monkeypatch.setattr(Journal, "publishing", publishing)
    monkeypatch.setattr(Journal, "usage_snapshot", snapshot)
    return launch, out


def summary(out):
    return (out / "summary.md").read_text(encoding="utf8")


def test_index_only_keeps_zero_and_skips_unknown_or_incomplete_for_mean():
    rows = [
        row(100, num_llm_calls=4),
        row(0, repeat=2, num_llm_calls=0),
        row(None, repeat=3),
        row(9, repeat=4, usage_incomplete=True),
        row(5, repeat=5, error="failed"),
    ]
    text = batch.summarise(rows, ["X"])
    assert "50 / 0-100 (2/4 used) | 2 / 0-4 (2/4 used)" in text
    assert "Index only" in text and "Earlier attempts may be missing" in text
    assert "| Successful | 4 | 109 | 1 | 1 |" in text
    assert "| All | 5 | 114 | 1 | 2 |" in text


@pytest.mark.parametrize("bad", [None, -1, False, "3", 0.5])
def test_missing_or_invalid_counter_is_never_a_zero(bad):
    text = batch.summarise([row(bad)], ["X"])
    assert "- (0/1 used)" in text and "| All | 1 | unknown | 1 | 0 |" in text


def test_failed_dispatches_survive_a_successful_retry(lab):
    run, out = lab
    assert run("--max-starts", "3", reply={"total_tokens": 7, "error": "pilot_exit", "exit": 1}) == 1
    assert run("--retry-failed", reply={"total_tokens": 8, "error": "pilot_timeout"}) == 1
    assert run("--retry-failed", reply={"total_tokens": 12}) == 0
    assert run() == 0
    assert len(batch.read_runs(out / "runs.jsonl")) == 1
    text = summary(out)
    assert "| 3 | 3 | 0 | 0 |" in text and "Runs: 1 finished, 0 failed" in text
    assert "| Failed | 2 | 15 | 0 | 2 |" in text
    assert "| Successful | 1 | 12 | 0 | 0 |" in text
    assert "| All | 3 | 27 | 0 | 2 |" in text


def test_no_index_yet_and_interrupted_reservation_remain_visible(lab):
    run, out = lab
    with pytest.raises(KeyboardInterrupt):
        run(reply="interrupted")
    assert not (out / "runs.jsonl").exists()
    assert "| Unresolved | 1 | unknown | 1 | 0 |" in summary(out)
    assert run("--retry-failed", reply={"total_tokens": 4, "usage_incomplete": True}) == 0
    text = summary(out)
    assert "| 2 | none | 1 | 0 |" in text and "| All | 2 | 4 | 1 | 1 |" in text
    assert "| Successful | 1 | 4 | 0 | 1 |" in text


@pytest.mark.parametrize("phase", ["stage", "index", "finish"])
def test_other_shard_observes_one_ready_success_without_publishing_it(lab, monkeypatch, phase):
    run, out = lab
    original = Journal.stage if phase == "stage" else Journal.finish

    def crash(*args):
        if phase != "index":
            original(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage" if phase == "stage" else "finish", crash)
        with pytest.raises(KeyboardInterrupt):
            run("--shard", "2/2", "--repeats", "2", reply={"total_tokens": 13})
    ready = out / ".batch/ready-2.json"
    before = ready.read_bytes()
    assert run("--shard", "1/2", "--repeats", "2", reply={"total_tokens": 9}) == 0
    assert ready.read_bytes() == before
    text = summary(out)
    pending = int(phase != "finish")
    assert f"| 2 | none | {pending} | {pending} |" in text
    assert "| Successful | 2 | 22 | 0 | 0 |" in text and "| All | 2 | 22 | 0 | 0 |" in text
    assert run("--shard", "2/2", "--repeats", "2") == 0
    assert not ready.exists() and "| All | 2 | 22 | 0 | 0 |" in summary(out)


@pytest.mark.parametrize("older_manifest", [False, True])
def test_adopted_failure_may_predate_counter_retention(lab, older_manifest):
    run, out = lab
    out.mkdir(parents=True)
    (out / "runs.jsonl").write_text(json.dumps(row(8, error="failed")) + "\n", encoding="utf8")
    with pytest.raises(SystemExit, match="accept-legacy"):
        run()
    assert not (out / "summary.md").exists()
    with pytest.raises(SystemExit, match="retry-failed"):
        run("--accept-legacy", "--max-starts", "2")
    assert "| Failed | 1 | 8 | 0 | 1 |" in summary(out)
    if older_manifest:
        manifest = out / ".batch/plan.json"
        config = json.loads(manifest.read_bytes())
        config["legacy"]["X-r1.json"].pop("total_tokens")
        manifest.write_text(json.dumps(config), encoding="utf8")
    assert run("--retry-failed", reply={"total_tokens": 10}) == 0
    text = summary(out)
    assert "Earlier attempts may be missing" in text
    assert ("| All | 2 | 10 | 1 | 0 |" if older_manifest else "| All | 2 | 18 | 0 | 1 |") in text


def test_missing_or_inconsistent_usage_never_suggests_a_new_run(lab):
    run, out = lab
    assert run(reply={"total_tokens": 7}) == 0
    journal = Journal(out)
    (receipt,) = journal.starts.glob("*.json")
    receipt.write_text(json.dumps({**json.loads(receipt.read_bytes()), "total_tokens": 700}), encoding="utf8")
    with journal.publishing():
        text = batch.summarise(batch.read_runs(out / "runs.jsonl"), ["X"], journal=journal)
    assert "Usage unavailable" in text and "| All |" not in text
    empty = batch.summarise([], [])
    assert "No recorded usage" in empty
    assert "--retry" not in text + empty and "--accept" not in text + empty
