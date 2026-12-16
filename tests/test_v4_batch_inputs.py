"""V4 batch recovery with temporary inputs and two in-memory CLI boundaries."""

import json
from hashlib import sha256

import pytest
import test_v4_inputs as inputs
import test_v4_pilot_inputs as fixtures

from scripts import holmes_batch as batch
from scripts import holmes_pilot as pilot
from triage import boutique_noise, v4_inputs
from triage.batch_journal import Journal
from triage.grading import digest
from triage.v4_inputs import PLAN, RECEIPT

stub_pilot, experiment, trial, run = fixtures.stub_pilot, fixtures.experiment, fixtures.trial, fixtures.run
MORE = ("--max-starts", "9", "--repeats", "2")


def _read(path):
    return json.loads(path.read_bytes())


def _write(path, value):
    path.write_bytes((json.dumps(value) + "\n").encode())


@pytest.fixture
def lab(run, monkeypatch, tmp_path):
    run.root = tmp_path
    run.journal = Journal(run.out)
    run.answer = run.out / "S01-r1.json"
    run.index = run.out / "runs.jsonl"

    def catalog():
        if run.noises is None:
            raise ValueError("cannot read noise catalog")
        return run.noises

    monkeypatch.setattr(batch, "load_noises", catalog)
    return run


@pytest.mark.parametrize("mode", ["none", "random", "old_oomkill,failing_job"])
def test_each_job_uses_its_draw_and_larger_repeat_target_keeps_binding(lab, mode):
    (case,) = lab.scenarios
    expected = v4_inputs.capture(lab.root, {"S01": case}, ["S01"], mode, lab.noises)
    flags = ("--noise", mode)
    assert lab.invoke(*flags, "--max-starts", "1") == 0
    assert _read(lab.journal.manifest)["plan"][PLAN] == expected
    assert lab.invoke(*flags, *MORE) == lab.invoke(*flags, *MORE) == 0
    config = _read(lab.journal.manifest)
    assert config["plan"][PLAN] == expected and "private-" not in json.dumps(config)
    assert len(lab.pilots) == len(lab.asks) == len(config["tickets"]) == 2
    lines = lab.index.read_bytes().splitlines()
    assert len(lines) == 2
    for rep, line in enumerate(lines, 1):
        row = json.loads(line)
        draw = boutique_noise.choose(mode, "S01", rep, lab.noises, boutique=True)
        raw = _read(lab.out / f"S01-r{rep}.json")
        assert row["repeat"] == rep and row["noise"] == draw
        assert row[RECEIPT] == raw[RECEIPT] == lab.receipt(draw)
        assert PLAN not in raw and PLAN not in row


def test_no_marker_on_older_questions_in_a_mixed_batch(lab):
    lab.scenarios.append(inputs.case("S02", network=False, bank=3, answer=lab.scenarios[0]["answer"]))
    assert lab.invoke("--scenarios", "S01,S02") == 0
    binding = _read(lab.journal.manifest)["plan"][PLAN]
    assert set(binding["cases"]) == {"S01"}
    first, second = map(json.loads, lab.index.read_bytes().splitlines())
    assert first[RECEIPT] == lab.receipt([])
    assert RECEIPT not in second and RECEIPT not in _read(lab.out / "S02-r1.json")
    assert fixtures.FLAG not in lab.pilots[1]


def test_missing_injector_on_a_peer_shard_stops_the_first_reservation(lab):
    lab.scenarios.append(inputs.case("S02"))
    assert not (lab.root / inputs.injector("S02")).exists()
    with pytest.raises(SystemExit, match="V4"):
        lab.invoke("--scenarios", "S01,S02", "--shard", "2/2")
    assert not lab.pilots and not lab.journal.manifest.exists()
    assert not list(lab.journal.starts.glob("*.json"))


def _pending(lab, monkeypatch, *flags):
    stage = Journal.stage

    def stop(*args, **kwargs):
        stage(*args, **kwargs)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Journal, "stage", stop)
        with pytest.raises(KeyboardInterrupt):
            lab.invoke(*flags, "--max-starts", "1")
    (ready,) = lab.journal.directory.glob("ready-*.json")
    return ready


def _edit_pending(lab, ready, damage):
    """Refresh ordinary artifact hashes to isolate checks of the V4 assignment itself."""
    config = _read(lab.journal.manifest)
    item = _read(ready)
    row = item["row"]
    attempt = lab.journal.directory / "attempts" / row["dispatch"] / lab.answer.name
    raw = _read(attempt)
    if damage in ("legacy", "extra_raw", "extra_row", "missing_plan"):
        config["plan"].pop(PLAN)
        _write(lab.journal.manifest, config)
    if damage in ("legacy", "extra_raw", "missing_row"):
        row.pop(RECEIPT)
    if damage in ("legacy", "extra_row", "missing_raw"):
        raw.pop(RECEIPT)
    if damage == "wrong_raw":
        raw[RECEIPT] = "1" * 64
    if damage == "wrong_row":
        row[RECEIPT] = "2" * 64
    if damage == "other_draw":
        row["noise"] = ["failing_job"] if row["noise"] != ["failing_job"] else ["old_oomkill"]
        row[RECEIPT] = raw[RECEIPT] = lab.receipt(row["noise"])
    _write(attempt, raw)
    row["answer_sha256"] = item["sha256"] = sha256(attempt.read_bytes()).hexdigest()
    item["row_sha256"] = digest(row)
    _write(ready, item)


def _change(lab, change):
    if change == "definition":
        lab.scenarios = [dict(lab.scenarios[0], answer={"cause_category": "revised"})]
    elif change == "missing_catalog":
        lab.noises = None
    elif change == "reordered_catalog":
        lab.noises = lab.noises[::-1]
    elif change == "revised_catalog":
        lab.noises = [dict(item, description="revised") for item in lab.noises]
    elif change == "missing_file":
        (lab.root / inputs.BASE).unlink()
    else:
        assert change == "manifest"
        (lab.root / inputs.AMBIENT).write_bytes(b"revision\n")


@pytest.mark.parametrize(
    "change", ["legacy", "definition", "manifest", "missing_file", "missing_catalog", "reordered_catalog"]
)
def test_recover_verified_answer_without_extending_the_saved_plan(lab, monkeypatch, change):
    flags = ("--noise", "random")
    ready = _pending(lab, monkeypatch, *flags)
    if change == "legacy":
        _edit_pending(lab, ready, change)
    else:
        _change(lab, change)
    before = lab.journal.manifest.read_bytes()
    item = _read(ready)
    with pytest.raises(SystemExit, match="V4"):
        lab.invoke(*flags, *MORE)
    assert not ready.exists() and _read(lab.index) == item["row"]
    assert sha256(lab.answer.read_bytes()).hexdigest() == item["sha256"]
    assert lab.invoke(*flags) == 0
    assert lab.journal.manifest.read_bytes() == before
    assert len(lab.asks) == len(lab.pilots) == 1


@pytest.mark.parametrize(
    "damage",
    [
        "missing_plan",
        "missing_row",
        "wrong_row",
        "missing_raw",
        "wrong_raw",
        "extra_row",
        "extra_raw",
        "other_draw",
    ],
)
def test_inconsistent_pending_assignment_blocks_owner_and_peer(lab, monkeypatch, damage):
    flags = ("--noise", "random", "--shard")
    ready = _pending(lab, monkeypatch, *flags, "2/2")
    _edit_pending(lab, ready, damage)
    before = ready.read_bytes(), lab.journal.manifest.read_bytes()
    for shard in ("1/2", "2/2"):
        with pytest.raises(SystemExit):
            lab.invoke(*flags, shard, *MORE)
        assert (ready.read_bytes(), lab.journal.manifest.read_bytes()) == before
        assert not lab.answer.exists() and not lab.index.exists() and len(lab.pilots) == 1


@pytest.mark.parametrize("missing", [False, True])
def test_inconsistent_published_row_blocks_budget_change_even_with_updated_receipt(lab, missing):
    assert lab.invoke("--max-starts", "1") == 0
    row = _read(lab.index)
    if missing:
        row.pop(RECEIPT)
    else:
        row[RECEIPT] = "0" * 64
    _write(lab.index, row)
    receipt = lab.journal.starts / (row["dispatch"] + ".json")
    _write(receipt, {**_read(receipt), "row_sha256": digest(row)})
    before = lab.journal.manifest.read_bytes()
    with pytest.raises(SystemExit, match="V4"):
        lab.invoke(*MORE)
    assert before == lab.journal.manifest.read_bytes() and len(lab.pilots) == 1


@pytest.mark.parametrize("change", ["manifest", "definition", "revised_catalog", "missing_catalog"])
def test_change_after_reset_preserves_first_result_without_reserving_another(lab, monkeypatch, change):
    original = batch.run_one

    def after_reset(*args, **kwargs):
        row = original(*args, **kwargs)
        assert not row.get("error") and lab.lifecycle[-1] == "reset"
        _change(lab, change)
        return row

    monkeypatch.setattr(batch, "run_one", after_reset)
    with pytest.raises(SystemExit, match="V4"):
        lab.invoke("--noise", "random", *MORE)
    assert _read(lab.index)[RECEIPT] == _read(lab.answer)[RECEIPT]
    (start,) = lab.journal.starts.glob("*.json")
    assert _read(start)["state"] == "success" and _read(start)["total_tokens"] == 17
    assert len(_read(lab.journal.manifest)["tickets"]) == len(lab.pilots) == len(lab.asks) == 1


def test_unregistered_v4_results_can_be_summarised_but_not_adopted(lab):
    assert lab.invoke() == 0
    archive = lab.out.parent / "archive"
    archive.mkdir()
    answer = archive / lab.answer.name
    raw, row = _read(lab.answer), _read(lab.index)
    del raw[RECEIPT], row[RECEIPT], row["dispatch"]
    _write(answer, raw)
    row["answer_file"] = str(answer.relative_to(lab.root))
    row["answer_sha256"] = sha256(answer.read_bytes()).hexdigest()
    _write(archive / lab.index.name, row)
    flags = ("--tag", "archive")
    assert lab.invoke(*flags) == 0
    for options in (MORE, ("--accept-legacy", *MORE)):
        with pytest.raises(SystemExit, match="V4"):
            lab.invoke(*flags, *options)
    assert not Journal(archive).manifest.exists() and len(lab.pilots) == 1


def test_even_a_valid_digest_cannot_turn_a_failed_row_into_a_verified_attempt(lab, monkeypatch):
    def failed(*args):
        return {"error": "holmes_timeout", "exit": None, "total_tokens": 19, "usage_incomplete": True}

    with monkeypatch.context() as patch:
        patch.setattr(pilot.holmes_io, "run_cli", failed)
        assert lab.invoke("--max-starts", "1") == 1
    row = _read(lab.index)
    assert row["error"] and row["total_tokens"] == 19 and RECEIPT not in row
    before = lab.journal.manifest.read_bytes()
    _write(lab.index, {**row, RECEIPT: lab.receipt([])})
    with pytest.raises(SystemExit, match="V4"):
        lab.invoke("--retry-failed", *MORE)
    assert before == lab.journal.manifest.read_bytes() and len(lab.pilots) == 1
    _write(lab.index, row)
    assert lab.invoke("--retry-failed", "--max-starts", "2") == 0
    assert _read(lab.index)[RECEIPT] == lab.receipt([]) and len(lab.pilots) == 2
