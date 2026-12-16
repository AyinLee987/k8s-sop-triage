"""Blind wording comparisons must recheck independent, synthetic monitor evidence."""

import json
from pathlib import Path

import pytest
from test_compact_sample_proof import as_compact
from test_route_review import EVERY
from test_route_sample_proof import case as full_sample
from test_sample_match import twin
from test_trajectory_draft import load, prepare_one, save

from scripts import review_pairs
from scripts.route_claim_repro import _record
from triage import sample_match
from triage.reviewer import digest


def _matrix_batch(tmp_path, *, logs=False):
    raw, counter = twin(False, with_logs=logs)
    report = json.loads(raw["result"])
    [root] = report["root_causes"]
    report["explanation"] = root["explains"]
    root.update(explains="下单延迟增加。", cause="unknown")
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report)
    samples = tmp_path / "private-samples"
    sample_match.publish(samples, raw, counter)
    return *prepare_one(tmp_path, raw, sample_dir=samples), samples


def _reject(src, batch, out, samples):
    with pytest.raises(ValueError):
        review_pairs.prepare(batch, out, source=src, wording=True, sample_dir=samples)
    assert not out.exists()


@pytest.mark.parametrize("logs", [False, True])
def test_compare_top_level_explanation_without_exporting_the_companion(tmp_path, capsys, logs):
    src, batch, draft, samples = _matrix_batch(tmp_path, logs=logs)
    raw = load(src)
    [edit] = load(draft)["edits"]
    matrix = sample_match.restore(samples, raw)["matrix"]
    assert edit["field"] == "explanation" and edit["basis"] == "sample.matrix"
    assert edit["matrix_digest"] == digest(matrix)
    out = tmp_path / "blind"
    args = [
        "prepare",
        str(batch),
        "--source",
        str(src),
        "--out",
        str(out),
        "--wording",
        "--sample-dir",
        str(samples),
    ]
    assert review_pairs.main(args) == 0
    text = capsys.readouterr()
    assert json.loads(text.out)["blind_ids"] == 2 and not text.err
    key = load(out / "private.json")
    row = key["runs"][draft.parent.name]
    original = row["original"]
    assert row["arms"]["baseline"]["code"] == original
    arm = row["arms"]["wording"]
    assert arm["state"] == "changed" and arm["proposed"] and not arm["request_reserved"]
    assert arm["code"] != original
    answer = json.loads(raw["result"]) | {"not_causes": [], "unexplained": []}
    replacement = "事后核对本次监控采集的 6 笔请求，耗时 >180 毫秒的 3 笔中，2 笔为下单尝试，1 笔来自其他接口"
    revised = answer | {"explanation": replacement}
    alias = key["questions"]["incident"]
    assert load(out / "reports.json") == {
        "batch": digest(key),
        "answers": {
            original: {"question": alias, "report": answer},
            arm["code"]: {"question": alias, "report": revised},
        },
    }
    assert arm["report_digest"] == digest(revised)
    assert load(src) == raw

    legacy = tmp_path / "ordinary"
    assert review_pairs.prepare(batch, legacy, source=src)["blind_ids"] == 1
    [row] = load(legacy / "private.json")["runs"].values()
    assert set(row["arms"]) == {"baseline"}
    [ordinary] = load(legacy / "reports.json")["answers"].values()
    assert "explanation" not in ordinary["report"]
    assert "explains" not in ordinary["report"]["root_causes"][0]


@pytest.mark.parametrize("option", ["missing_source", "without_wording"])
def test_cli_requires_source_and_explicit_wording(tmp_path, capsys, option):
    src, batch, _, samples = _matrix_batch(tmp_path)
    out = tmp_path / "blind"
    flags = ["--wording"] if option == "missing_source" else ["--source", str(src)]
    args = ["prepare", str(batch), "--out", str(out), "--sample-dir", str(samples), *flags]
    with pytest.raises(SystemExit) as exc:
        review_pairs.main(args)
    text = capsys.readouterr()
    assert exc.value.code == 2 and not text.out and str(tmp_path) not in text.err
    assert not out.exists()


@pytest.mark.parametrize("logs", [True, False])
def test_local_sample_copy_cannot_replace_a_missing_wrong_or_ambiguous_matrix(tmp_path, logs):
    raw, counter = twin(False, with_logs=logs)
    same, support = twin(True, with_logs=logs)
    assert raw == same
    right, wrong = tmp_path / "right", tmp_path / "wrong"
    sample_match.publish(right, raw, counter)
    sample_match.publish(wrong, same, support)
    src, batch, draft = prepare_one(tmp_path, raw, sample_dir=right)
    assert load(draft.with_name("sample.json"))["matrix"] == sample_match.restore(right, raw)["matrix"]
    assert sample_match.restore(right, raw)["matrix"] != sample_match.restore(wrong, raw)["matrix"]
    for samples in (None, tmp_path / "missing", wrong):
        _reject(src, batch, tmp_path / "blind", samples)
    with pytest.raises(FileExistsError):
        sample_match.publish(right, same, support)
    assert sample_match.restore(right, raw)["reason"] == "ambiguous"
    _reject(src, batch, tmp_path / "blind", right)


@pytest.mark.parametrize("change", ["later_sample", "removed", "matrix_digest", "replacement", "source"])
def test_no_silent_addition_loss_or_reuse_of_a_stale_preview(tmp_path, change):
    if change == "later_sample":
        raw, counter = twin(False)
        src, batch, draft = prepare_one(tmp_path, raw)
        assert not draft.exists()
        samples = tmp_path / "later"
        sample_match.publish(samples, raw, counter)
    else:
        src, batch, draft, samples = _matrix_batch(tmp_path)
        if change == "source":
            save(src, load(src) | {"changed": True})
        elif change == "removed":
            draft.unlink()
            summary = batch / "local/summary.json"
            save(summary, load(summary) | {"wording_notes": 0})
        else:
            saved = load(draft)
            saved["edits"][0][change] = "0" * 64
            save(draft, saved)
    _reject(src, batch, tmp_path / "blind", samples)


@pytest.mark.parametrize("link", ["src", "draft", "parent", "samples", "sample"])
def test_linked_evidence_is_rejected_even_if_the_content_matches(tmp_path, monkeypatch, link):
    src, batch, draft, samples = _matrix_batch(tmp_path)
    sample = samples / digest(load(src)) / "sample.json"
    target = {"src": src, "draft": draft, "parent": draft.parent, "samples": samples, "sample": sample}[link]
    assert target.exists()
    # Emulate the link bit without requiring Windows symlink privileges.
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == target or original(path))
    _reject(src, batch, tmp_path / "blind", samples)


def _routes(compact):
    left, matching = full_sample(False)
    raw = _record(left["before"], left["route_counts"], EVERY)
    if compact:
        raw, _ = as_compact((raw, matching))
    return raw, matching


@pytest.mark.parametrize("compact", [False, True])
def test_public_count_needs_no_companion_but_a_new_conflict_stops_comparison(tmp_path, compact):
    raw, matching = _routes(compact)
    src, batch, draft = prepare_one(tmp_path, raw)
    [edit] = load(draft)["edits"]
    assert edit["basis"] == ("prompt.slow_orders" if compact else "prompt.routes")
    samples = tmp_path / "samples"
    # Missing data is neutral for an edit already justified by visible counts.
    assert (
        review_pairs.prepare(batch, tmp_path / "public", source=src, wording=True, sample_dir=samples)[
            "blind_ids"
        ]
        == 2
    )
    path = sample_match.publish(samples, raw, matching) / "sample.json"
    other, conflicting = full_sample(True)
    swapped = sample_match.diagnose(other, conflicting)["matrix"]
    assert swapped != load(path)["matrix"]
    save(path, load(path) | {"matrix": swapped})
    assert sample_match.restore(samples, raw)["reason"] == "invalid"
    _reject(src, batch, tmp_path / "blind", samples)


@pytest.mark.parametrize("compact", [False, True])
def test_registered_veto_survives_later_agreement_and_cannot_be_removed(tmp_path, compact):
    raw, matching = _routes(compact)
    _, conflicting = full_sample(True)
    src, batch, draft = prepare_one(tmp_path, raw, sample=conflicting)
    warning = draft.with_name("sample.json")
    [entry] = load(batch / "local/index.json").values()
    assert not draft.exists() and entry["route_conflict_digest"] == digest(load(warning))
    assert load(warning)["reason"] == "measurement"
    samples = tmp_path / "samples"
    sample_match.publish(samples, raw, matching)
    assert "matrix" in sample_match.restore(samples, raw)
    out = tmp_path / "blind"
    assert review_pairs.prepare(batch, out, source=src, wording=True, sample_dir=samples)["blind_ids"] == 1
    [row] = load(out / "private.json")["runs"].values()
    arm = row["arms"]["wording"]
    assert arm["state"] == "unchanged" and arm["code"] == row["original"] and not arm["proposed"]
    save(warning, load(warning) | {"reason": "invalid"})
    _reject(src, batch, tmp_path / "tampered", samples)
    warning.unlink()
    _reject(src, batch, tmp_path / "deleted", samples)
