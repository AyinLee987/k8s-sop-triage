"""Concurrent paid-run guardrails exercised with temporary local fakes only."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import holmes_batch as batch
from triage.batch_journal import Journal

WORKER = r"""
import json, sys, time
from pathlib import Path
from scripts import holmes_batch as hb
hb.REPO = Path(sys.argv.pop(1))
hb.load_scenarios = lambda **_: [{"id":i,"answer":{}} for i in ("S01","S02")]
hb.grade = lambda *a: {"auto_correct":False}
def run(key,out,*args,**kwargs):
    time.sleep(.02)
    out.write_text('{"result":"synthetic"}',encoding="utf8")
    return {"scenario":key,"answer":"synthetic","exit":0,"total_tokens":11,
            "num_llm_calls":1,"tool_calls":1,"wall_s":1}
hb.run_one=run
raise SystemExit(hb.main())
"""


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: [{"id": i, "answer": {}} for i in ("S01", "S02")])
    monkeypatch.setattr(batch, "grade", lambda *a: {"auto_correct": False})
    calls = []

    def invoke(*extra, failure=None):
        def run(key, out, *args, **kw):
            calls.append(out)
            if failure == "crash":
                raise RuntimeError("abrupt crash")
            if failure != "missing":
                out.write_text('{"result":"synthetic"}', encoding="utf8")
            rec = {
                "scenario": key,
                "answer": "synthetic",
                "exit": 0,
                "total_tokens": 11,
                "num_llm_calls": 1,
                "tool_calls": 1,
                "wall_s": 1,
                "answer_file": str(out),
            }
            if failure == "exit":
                rec.update(error="pilot_exit", exit=1)
            return rec

        monkeypatch.setattr(batch, "run_one", run)
        monkeypatch.setattr(
            sys, "argv", ["batch", "--scenarios", "S01,S02", "--tag", "unit", "--repeats", "1", *extra]
        )
        return batch.main()

    return invoke, calls, tmp_path / "results/holmes_batch/unit"


def test_cap_is_persistent_and_can_be_explicitly_increased(launch):
    invoke, calls, out = launch
    with pytest.raises(SystemExit, match="limit reached"):
        invoke("--max-starts", "1")
    with pytest.raises(SystemExit, match="limit reached"):
        invoke()
    assert len(calls) == 1
    assert invoke("--max-starts", "2") == 0
    assert invoke() == 0
    assert len(calls) == 2 and len(list(out.glob("S*-r*.json"))) == 2
    assert all(not f.exists() for f in calls)
    assert len((out / "runs.jsonl").read_bytes().splitlines()) == 2
    with pytest.raises(SystemExit, match="conflicting batch limit"):
        invoke("--max-starts", "1")


@pytest.mark.parametrize("failure", ["exit", "crash", "missing"])
def test_interruptions_never_get_free_automatic_retries(launch, failure):
    invoke, calls, out = launch
    if failure == "crash":
        with pytest.raises(RuntimeError):
            invoke("--max-starts", "1", failure=failure)
    else:
        assert invoke("--max-starts", "1", failure=failure) == 1
        assert json.loads((out / "runs.jsonl").read_bytes())["grade"] is None
    assert not list(out.glob("S*-r*.json"))
    with pytest.raises(SystemExit, match="interrupted"):
        invoke()
    with pytest.raises(SystemExit, match="limit reached"):
        invoke("--retry-failed")
    assert len(calls) == 1
    assert invoke("--max-starts", "3", "--retry-failed") == 0
    assert len(calls) == 3 and len(set(calls)) == 3
    states = sorted(json.loads(p.read_bytes())["state"] for p in (out / ".batch/starts").glob("*.json"))
    assert states == ["reserved" if failure == "crash" else "failed", "success", "success"]
    if failure == "exit":
        assert calls[0].exists()


@pytest.mark.parametrize(
    "extra", [["--max-steps", "1"], ["--metrics"], ["--scenarios", "S02,S01"], ["--prompt", "v4"]]
)
def test_cannot_mix_conditions_under_the_same_tag(launch, extra):
    invoke, calls, _ = launch
    assert invoke() == 0
    with pytest.raises(SystemExit, match="parameters"):
        invoke(*extra)
    assert len(calls) == 2


def test_missing_receipt_or_success_artifact_is_not_a_new_run(launch):
    invoke, calls, out = launch
    assert invoke() == 0
    answer = out / "S01-r1.json"
    backup = answer.with_suffix(".bak")
    answer.rename(backup)
    with pytest.raises(SystemExit, match="missing successful"):
        invoke()
    backup.rename(answer)
    receipt = next((out / ".batch/starts").glob("*.json"))
    receipt.rename(receipt.with_suffix(".bak"))
    with pytest.raises(SystemExit, match="receipts"):
        invoke()
    assert len(calls) == 2


def test_same_shard_cannot_pay_twice(launch):
    invoke, calls, out = launch
    with Journal(out).exclusive(1):
        with pytest.raises(SystemExit, match="lock"):
            invoke()
    assert not calls


@pytest.mark.parametrize("cap", [3, 6])
def test_real_concurrent_processes_share_one_cap_and_union(tmp_path, cap):
    commands = [
        [
            sys.executable,
            "-c",
            WORKER,
            str(tmp_path),
            "--tag",
            "parallel",
            "--scenarios",
            "S01,S02",
            "--shard",
            shard,
            "--max-starts",
            str(cap),
        ]
        for shard in ("1/2", "2/2")
    ]
    procs = [
        subprocess.Popen(
            cmd, cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )
        for cmd in commands
    ]
    for proc in procs:
        _, err = proc.communicate(timeout=30)
        assert proc.returncode == 0 or (cap < 6 and b"limit reached" in err), err
    out = tmp_path / "results/holmes_batch/parallel"
    rows = [json.loads(line) for line in (out / "runs.jsonl").read_bytes().splitlines()]
    assert len(rows) == len({(r["repeat"], r["scenario"]) for r in rows}) == cap
    assert len(list((out / ".batch/starts").glob("*.json"))) == cap
    assert len(list(out.glob("S*-r*.json"))) == cap
    assert all((tmp_path / r["answer_file"]).is_file() for r in rows)
    assert f"Runs: {cap} finished" in (out / "summary.md").read_text(encoding="utf8")


@pytest.mark.parametrize("crash_point", ["answer", "index", "receipt", "cleanup"])
def test_can_resume_a_confirmed_answer_without_repeating_it(monkeypatch, launch, crash_point):
    from triage import batch_journal as state

    invoke, calls, out = launch
    with monkeypatch.context() as m:

        def crash(*args, **kwargs):
            raise OSError("interrupted publication")

        if crash_point == "answer":
            m.setattr(Path, "rename", crash)
        elif crash_point == "index":
            save = state.write_atomic

            def interrupted(path, text):
                if path.name == "runs.jsonl":
                    crash()
                save(path, text)

            m.setattr(state, "write_atomic", interrupted)
        elif crash_point == "receipt":
            m.setattr(Journal, "finish", crash)
        else:
            unlink = Path.unlink

            def broken(path, *args, **kwargs):
                if path.name == "ready-1.json":
                    crash()
                return unlink(path, *args, **kwargs)

            m.setattr(Path, "unlink", broken)
        with pytest.raises(OSError, match="interrupted"):
            invoke("--max-starts", "2")
    assert len(calls) == 1 and (out / ".batch/ready-1.json").exists()
    assert invoke() == 0
    assert len(calls) == 2 and not (out / ".batch/ready-1.json").exists()
    assert len((out / "runs.jsonl").read_bytes().splitlines()) == 2
    assert all(json.loads(p.read_bytes())["state"] == "success" for p in (out / ".batch/starts").glob("*.json"))


def test_changed_pending_answer_cannot_be_adopted(launch, monkeypatch):
    invoke, calls, out = launch

    def fail(*_):
        raise OSError("stopped")

    with monkeypatch.context() as m:
        m.setattr(Path, "rename", fail)
        with pytest.raises(OSError):
            invoke()
    calls[0].write_text('{"result":"wrong"}', encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        invoke("--retry-failed")
    assert len(calls) == 1 and not (out / "runs.jsonl").exists()
