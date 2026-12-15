"""A rejected private join must not unlock edits based on the disputed public counts."""

import json
from pathlib import Path

import pytest
from test_reported_series import root
from test_route_sample_proof import case
from test_trajectory_draft import load, prepare_one, save

from scripts.route_claim_repro import CLAIMS, _record
from scripts.trajectory_draft import materialize
from triage import sample_match, wording
from triage.reviewer import digest, packet
from triage.trajectory import review


def pair():
    public, matching = case(False)
    other, conflicting = case(True)
    assert public["before"] == other["before"]
    record = _record(public["before"], public["route_counts"], CLAIMS["all_checkout_slow"].format(op="≥"))
    return record, matching, conflicting


def rejected_sample(folder, raw, matching, conflicting, reason):
    if reason == "measurement":
        return {"sample": conflicting}
    dest = sample_match.publish(folder, raw, matching)
    if reason == "invalid":
        # Same summary, three slow orders in the private poll, two in the initial message.
        path = dest / "sample.json"
        save(path, load(path) | {"matrix": conflicting._matrix})
    else:
        dest.with_name(dest.name + ".ambiguous").mkdir()
    return {"sample_dir": folder}


@pytest.mark.parametrize("reason", ["measurement", "invalid", "ambiguous"])
def test_conflicts_suppress_both_sources_locally_and_on_preview(tmp_path, reason):
    raw, matching, conflicting = pair()
    options = rejected_sample(tmp_path / "samples", raw, matching, conflicting, reason)
    src, batch, draft = prepare_one(tmp_path, raw, **options)
    local, folder = batch / "local", draft.parent
    warning = load(folder / "sample.json")
    assert warning["reason"] == reason and "matrix" not in warning
    assert digest(warning) == load(local / "index.json")[folder.name]["route_conflict_digest"]
    assert load(batch / "packets" / f"{folder.name}.json") == packet(review(raw), folder.name)
    assert (local / "sample.md").is_file() and "暂停" in (folder / "review.md").read_text(encoding="utf8")
    for name in ("routes", "wording", "cross"):
        assert not (local / f"{name}.md").exists() and not (folder / f"{name}.json").exists()
    for name, directory in (("standalone", None), ("recheck", options.get("sample_dir"))):
        assert materialize(src, batch, tmp_path / name, sample_dir=directory)["reports"] == 0


@pytest.mark.parametrize("source", ["public", "missing", "matched"])
def test_absent_and_compatible_samples_allow_exactly_one_public_edit(tmp_path, source):
    raw, matching, _ = pair()
    options = {"public": {}, "missing": {"sample_dir": tmp_path / "absent"}, "matched": {"sample": matching}}
    src, batch, draft = prepare_one(tmp_path, raw, **options[source])
    assert (batch / "local/routes.md").is_file()
    [edit] = load(draft)["edits"]
    assert edit["basis"] == "prompt.routes"
    assert materialize(src, batch, tmp_path / "preview")["fields"] == 1


def test_other_edits_are_preserved(tmp_path):
    raw, _, conflicting = pair()
    report = json.loads(raw["result"])
    report["root_causes"].append(root())
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report)
    src, batch, draft = prepare_one(tmp_path, raw, sample=conflicting)
    [edit] = load(draft)["edits"]
    assert edit["code"] == "series_median"
    assert materialize(src, batch, tmp_path / "preview")["fields"] == 1


@pytest.mark.parametrize("bad", ["deleted", "linked", "unregistered", "reason", "source", "inserted"])
def test_a_conflict_is_not_permission_to_trust_a_saved_warning_or_draft(tmp_path, monkeypatch, bad):
    raw, _, conflicting = pair()
    src, batch, draft = prepare_one(tmp_path, raw, sample=conflicting)
    warning = draft.with_name("sample.json")
    index = batch / "local/index.json"
    entries = load(index)
    entry = entries[draft.parent.name]
    if bad == "deleted":
        warning.unlink()
    elif bad == "linked":
        original = Path.is_symlink
        monkeypatch.setattr(Path, "is_symlink", lambda p: p == warning or original(p))
    elif bad == "unregistered":
        del entry["route_conflict_digest"]
    elif bad == "reason":
        save(warning, load(warning) | {"reason": "ambiguous"})
    elif bad == "source":
        save(warning, load(warning) | {"record_digest": digest({})})
        entry["route_conflict_digest"] = digest(load(warning))
    else:
        save(draft, wording.plan(raw, review(raw), None, None, None))
        summary = index.with_name("summary.json")
        save(summary, load(summary) | {"wording_notes": 1})
    save(index, entries)
    with pytest.raises(ValueError):
        materialize(src, batch, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_newly_supplied_conflict_cannot_validate_a_public_draft(tmp_path):
    raw, matching, conflicting = pair()
    src, batch, draft = prepare_one(tmp_path, raw)
    assert draft.is_file()
    options = rejected_sample(tmp_path / "samples", raw, matching, conflicting, "invalid")
    with pytest.raises(ValueError):
        materialize(src, batch, tmp_path / "out", **options)
    assert not (tmp_path / "out").exists()
