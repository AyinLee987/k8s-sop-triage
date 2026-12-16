"""Reconstruct proposed reports from synthetic source records before assigning any blind IDs."""

import pytest
from test_reopen_overlap import _reply
from test_review_wording import _mixed
from test_trajectory_draft import load, prepare_one, save
from test_trajectory_review import ARGS, log_trace

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage.reviewer import propose

_PRIVATE = "private-candidate-marker"


def _external(root, src, batch, ticket, reply):
    replies, remote = root / "replies", root / "remote"
    replies.mkdir()
    save(replies / f"{ticket}.json", reply)
    review.reconcile(src, batch, replies, remote)
    return remote


@pytest.mark.parametrize("wording", [False, True])
@pytest.mark.parametrize(
    "target,change",
    [
        ("baseline", "object"),
        ("baseline", "cause"),
        ("baseline", "extra"),
        ("baseline", "evidence_bool"),
        ("external", "next_check"),
        ("external", "omitted"),
        ("external", "hidden"),
        ("external", "change_bool"),
        ("external", "object"),
    ],
)
def test_even_invisible_candidate_changes_block_publication(tmp_path, capsys, wording, target, change):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    original = src.read_bytes()
    ticket = spec.parent.name
    task = load(batch / "packets" / f"{ticket}.json")
    remote = _external(tmp_path, src, batch, ticket, propose(task))
    path = spec.with_name("candidate.json") if target == "baseline" else remote / f"{ticket}.json"
    item = load(path)
    claim = item["suggested_answer"]["root_causes"][1]
    if change == "extra":
        item["private_note"] = _PRIVATE
    elif change == "omitted":
        del claim["observed_pod_limits"]
    elif change == "hidden":
        item["suggested_answer"]["root_causes"][3]["evidence"][0] = _PRIVATE
    elif change in ("evidence_bool", "change_bool"):
        calls = claim["evidence_calls"] if change == "evidence_bool" else item["changes"][0]["calls"]
        calls[calls.index(1)] = True
    else:
        claim[change] = _PRIVATE
    save(path, item)
    out = tmp_path / "invalid"
    args = ["prepare", str(batch), "--source", str(src), "--reconciled", f"remote={remote}", "--out", str(out)]
    with pytest.raises(SystemExit) as exc:
        pairs.main(args + (["--wording"] if wording else []))
    assert exc.value.code == 2 and not out.exists() and src.read_bytes() == original
    captured = capsys.readouterr()
    assert not captured.out
    for secret in (_PRIVATE, ticket, str(src), "private-grading-marker", "Traceback"):
        assert secret not in captured.err


@pytest.mark.parametrize("subset", [True, False])
def test_external_review_can_reopen_just_one_of_two_exclusions_or_neither(tmp_path, subset):
    first = ("no_data", ARGS, "No logs")
    second = ("no_data", dict(ARGS, pod_name="currencyservice-y"), "No logs")
    raw = log_trace([first, second], [first, second])
    src, batch, spec = prepare_one(tmp_path, raw)
    ticket = spec.parent.name
    task = load(batch / "packets" / f"{ticket}.json")
    choices = [i for i, f in enumerate(task["trace"]["findings"]) if f["action"] == "reopen"]
    assert len(choices) == 2
    reply = _reply(task, choices[-1]) if subset else {"digest": task["digest"], "edits": []}
    remote = _external(tmp_path, src, batch, ticket, reply)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, reconciled={"external": remote}, wording=True)
    row = load(sheet / "private.json")["runs"][ticket]
    arm = row["arms"]["external"]
    assert arm["state"] == ("changed" if subset else "unchanged")
    assert (arm["code"] != row["original"]) is subset
    assert load(src) == raw


def test_external_abstention_cannot_replace_the_deterministic_baseline_even_if_counts_are_rebound(tmp_path):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    ticket = spec.parent.name
    index = batch / "local/index.json"
    entries = load(index)
    unchanged = {"digest": entries[ticket]["digest"], "edits": []}
    remote = _external(tmp_path, src, batch, ticket, unchanged)
    entries[ticket]["baseline_edits"] = 0
    save(index, entries)
    save(spec.with_name("baseline.json"), unchanged)
    save(spec.with_name("candidate.json"), load(remote / f"{ticket}.json"))
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src)
    assert not out.exists()


def test_a_genuine_candidate_does_not_authorize_a_mismatched_baseline_decision(tmp_path):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    path = spec.with_name("baseline.json")
    reply = load(path)
    assert reply["edits"]
    save(path, dict(reply, edits=[]))
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src, wording=True)
    assert not out.exists()


def test_ordinary_source_free_review_still_accepts_a_reconciled_proposal(tmp_path):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    ticket = spec.parent.name
    task = load(batch / "packets" / f"{ticket}.json")
    remote = _external(tmp_path, src, batch, ticket, propose(task))
    src.unlink()
    out = tmp_path / "blind"
    pairs.prepare(batch, out, reconciled={"remote": remote})
    row = load(out / "private.json")["runs"][ticket]
    assert row["arms"]["baseline"]["state"] == row["arms"]["remote"]["state"] == "changed"
    assert not (out / "reports.json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("baseline_edits", True),
        ("baseline_edits", 1.0),
        ("runs", True),
        ("received", 1.0),
        ("missing", False),
        ("proposed", 1.0),
    ],
)
def test_equal_but_non_integer_summary_counts_are_not_valid(tmp_path, field, value):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    ticket = spec.parent.name
    task = load(batch / "packets" / f"{ticket}.json")
    remote = _external(tmp_path, src, batch, ticket, propose(task))
    local = field == "baseline_edits"
    path = batch / "local/index.json" if local else remote / "summary.json"
    data = load(path)
    counters = data[ticket] if local else data
    assert counters[field] == value
    counters[field] = value
    save(path, data)
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src, reconciled={"external": remote})
    assert not out.exists()


def test_repeating_a_valid_finding_cannot_authorize_a_duplicate_proposal(tmp_path):
    src, batch, spec = prepare_one(tmp_path, _mixed())
    ticket = spec.parent.name
    task = load(batch / "packets" / f"{ticket}.json")
    remote = _external(tmp_path, src, batch, ticket, propose(task))
    path = remote / f"{ticket}.json"
    item = load(path)
    assert len(item["changes"]) == len(item["suggested_answer"]["unexplained"]) == 1
    item["changes"] *= 2
    item["suggested_answer"]["unexplained"] *= 2
    save(path, item)
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src, reconciled={"external": remote}, wording=True)
    assert not out.exists()
