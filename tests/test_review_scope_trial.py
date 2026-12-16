"""Synthetic blind comparisons of an isolated change to the scope of a failure claim."""

import json
import re
from copy import deepcopy

import pytest
from test_claim_focus_guards import _answer, base
from test_frontend_failures import SECRET
from test_review_wording import _views
from test_trajectory_draft import load, prepare_one, save

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage import claim_focus

_PRIVATE = "private-trial-marker"


def _case(card):
    raw = base(card)
    report = json.loads(raw["result"])
    report.update(
        explanation="保留整体说明。",
        unexplained=["尚无第二个时间段的记录。"],
        not_causes=[{"object": "cartservice", "why": "保留已有排除项。"}],
    )
    report["root_causes"][0]["explains"] = "保留主要解释。"
    if card:
        raw["tool_calls"].reverse()
    _answer(raw, report)
    assert claim_focus.project(raw)["state"] == "separated"
    return raw


@pytest.mark.parametrize("card", [True, False], ids=["payment", "shipping"])
@pytest.mark.parametrize("combined", [False, True])
def test_trial_changes_one_claim_only_and_never_stacks_wording_edits(tmp_path, card, combined):
    raw = _case(card)
    src, batch, spec = prepare_one(tmp_path, raw)
    ticket = spec.parent.name
    old = {p: p.read_bytes() for p in batch.rglob("*.json")}
    sheet = tmp_path / "blind"
    args = ["prepare", str(batch), "--scope-trial", "--source", str(src), "--out", str(sheet)]
    if combined:
        replies, external = tmp_path / "replies", tmp_path / "external"
        replies.mkdir()
        save(replies / f"{ticket}.json", load(spec.parent / "baseline.json"))
        review.reconcile(src, batch, replies, external)
        args.extend(["--wording", "--tool-evidence", "--reconciled", f"reviewer={external}"])
    assert pairs.main(args) == 0
    row = load(sheet / "private.json")["runs"][ticket]
    assert ("tool_evidence" in row) is combined
    views = _views(sheet, ticket)
    original = views["original"]
    assert views["baseline"] == original == json.loads(raw["result"])
    assert row["arms"]["baseline"]["code"] == row["original"]
    arm = row["arms"]["scope_trial"]
    assert arm["state"] == "changed" and arm["code"] != row["original"]
    assert arm["proposed"] and arm["received"] and arm["request_reserved"] is False
    index = 1
    expected = deepcopy(original)
    moved = expected["root_causes"].pop(index)
    assert moved["role"] == "secondary"
    candidate = views["scope_trial"]
    observation = candidate["unexplained"][-1]
    assert ("POST /cart/checkout" if card else "GET /cart") in observation
    assert re.search(r"(?<!\d)1(?!\d)" if card else r"(?<!\d)4(?!\d)", observation)
    assert all(token in observation for token in (moved["object"], "500", "待核实"))
    assert all(token not in observation for token in (moved["cause"], "贡献为 0", "窗口之外", "已排除"))
    expected["unexplained"].append(observation)
    assert candidate == expected
    if combined:
        assert views["reviewer"] == views["baseline"]
        wording = deepcopy(original)
        wording["root_causes"][index]["explains"] = views["wording"]["root_causes"][index]["explains"]
        assert views["wording"] == wording != original
        assert row["arms"]["wording"]["code"] != arm["code"]
    reports = load(sheet / "reports.json")
    assert len(reports["answers"]) == 2 + int(combined)
    assert load(sheet / "grades.json")["grades"] == dict.fromkeys(reports["answers"])
    public = json.dumps(reports, ensure_ascii=False)
    markers = (SECRET, "incident.json", ticket, "scope_trial", "reported_service", "evidence_calls")
    for marker in markers:
        assert marker not in public
    assert load(src) == raw and {p: p.read_bytes() for p in batch.rglob("*.json")} == old


def test_no_hit_reuses_code_and_unjudged_edits_do_not_count_as_fixes(tmp_path):
    src, batch, sheet = (tmp_path / name for name in ("src", "batch", "blind"))
    src.mkdir()
    unchanged = base(True)
    report = json.loads(unchanged["result"])
    report["root_causes"][1]["object"] = "paymentservice (frontend)"
    _answer(unchanged, report)
    assert claim_focus.project(unchanged)["state"] == "unchanged"
    cases = [_case(True), _case(False), unchanged, {"result": "broken report"}, {"record_only": True}]
    for i, raw in enumerate(cases, 1):
        save(src / f"FL01-r{i}.json", raw)
    review.prepare(src, batch)
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    rows = {r["source"]: r for r in load(sheet / "private.json")["runs"].values()}
    reports = load(sheet / "reports.json")["answers"]
    assert len(reports) == 5
    marks = load(sheet / "grades.json")
    for i, state in enumerate(("changed", "changed", "unchanged", "abstain", "record_only"), 1):
        row = rows[f"FL01-r{i}.json"]
        trial = row["arms"]["scope_trial"]
        assert trial["state"] == state
        if i > 3:
            assert trial["code"] is row["original"] is None
        else:
            assert (trial["code"] == row["original"]) is (i == 3)
            marks["grades"][row["original"]] = i != 1
            marks["grades"][trial["code"]] = i != 2

    unknown = pairs.score(sheet, sheet / "grades.json", tmp_path / "unjudged")["arms"]["scope_trial"]
    assert (unknown["changed"], unknown["unjudged"], unknown["paired"]) == (2, 3, 0)
    assert unknown["fixed"] == unknown["regressed"] == 0
    result = pairs.score(sheet, save(tmp_path / "marks.json", marks), tmp_path / "scored")
    stats = result["arms"]["scope_trial"]
    assert (stats["paired"], stats["fixed"], stats["regressed"], stats["kept_pass"]) == (3, 1, 1, 1)
    assert result["report_check"] == "verified"
    assert result["arms"]["baseline"]["changed"] == 0


def test_trial_requires_source_and_cannot_mask_an_external_arm(tmp_path):
    src, batch, _ = prepare_one(tmp_path, base(True))
    sheet, empty = tmp_path / "invalid", tmp_path / "external"
    empty.mkdir()
    with pytest.raises(ValueError):
        pairs.prepare(batch, sheet, scope_trial=True)
    with pytest.raises(SystemExit) as exc:
        pairs.main(["prepare", str(batch), "--scope-trial", "--out", str(sheet)])
    assert exc.value.code == 2 and not sheet.exists()
    with pytest.raises(ValueError):
        pairs.prepare(batch, sheet, source=src, scope_trial=True, reconciled={"scope_trial": empty})
    assert not sheet.exists()


def test_supported_failure_before_the_primary_is_not_moved(tmp_path):
    raw = _case(True)
    report = json.loads(raw["result"])
    report["root_causes"].reverse()
    _answer(raw, report)
    focus = claim_focus.project(raw)
    assert focus["state"] == "separated" and focus["failure"]["claim"] == "root_causes.0"
    src, batch, spec = prepare_one(tmp_path, raw)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    ticket = spec.parent.name
    row = load(sheet / "private.json")["runs"][ticket]
    arm = row["arms"]["scope_trial"]
    assert arm["state"] == "unchanged" and arm["code"] == row["original"]
    assert _views(sheet, ticket)["scope_trial"] == report


@pytest.mark.parametrize(
    "field,reference",
    [
        ("explanation", "根因二"),
        ("unexplained", "第二项"),
        ("explains", "root_causes.1"),
        ("why", "cause #2"),
        ("explanation", "次要根因"),
        ("unexplained", "第二个时间段"),
    ],
)
def test_retained_reference_to_a_moved_cause_would_dangle(tmp_path, field, reference):
    raw = _case(True)
    report = json.loads(raw["result"])
    text = f"另见{reference}。"
    if field == "why":
        report["not_causes"][0]["why"] = text
    elif field == "explains":
        report["root_causes"][0]["explains"] = text
    elif field == "unexplained":
        report[field] = [text]
    else:
        report[field] = text
    _answer(raw, report)
    assert claim_focus.project(raw)["state"] == "separated"
    src, batch, spec = prepare_one(tmp_path, raw)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    views = _views(sheet, spec.parent.name)
    if reference == "第二个时间段":
        assert views["scope_trial"]["unexplained"][0] == text
        assert views["scope_trial"]["root_causes"] == report["root_causes"][:1]
    else:
        assert views["scope_trial"] == views["original"] == report


def test_focus_file_cannot_choose_which_cause_is_moved(tmp_path):
    src, batch, spec = prepare_one(tmp_path, base(True))
    focus = spec.parent / "focus.json"
    altered = load(focus)
    altered["failure"].update(claim="root_causes.0", reported_service=_PRIVATE)
    save(focus, altered)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    views = _views(sheet, spec.parent.name)
    assert views["scope_trial"]["root_causes"] == views["original"]["root_causes"][:1]
    assert _PRIVATE not in json.dumps(views)


@pytest.mark.parametrize("damage", ["source", "wording"])
def test_changed_inputs_do_not_generate_blind_reports(tmp_path, capsys, damage):
    src, batch, spec = prepare_one(tmp_path, base(False))
    if damage == "source":
        save(src, {**load(src), "prompt": _PRIVATE})
    else:
        plan = load(spec)
        plan["edits"][0]["replacement"] = _PRIVATE
        save(spec, plan)
    sheet = tmp_path / "invalid"
    args = ["prepare", str(batch), "--scope-trial", "--source", str(src), "--out", str(sheet)]
    with pytest.raises(SystemExit) as exc:
        pairs.main(args)
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not sheet.exists()
    assert _PRIVATE not in captured.out + captured.err and str(src) not in captured.err


def test_changed_observation_cannot_reuse_grades_for_the_original_sheet(tmp_path):
    src, batch, spec = prepare_one(tmp_path, base(True))
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, scope_trial=True)
    row = load(sheet / "private.json")["runs"][spec.parent.name]
    candidate = row["arms"]["scope_trial"]["code"]
    marks = load(sheet / "grades.json")
    marks["grades"].update({row["original"]: False, candidate: True})
    reports = load(sheet / "reports.json")
    reports["answers"][candidate]["report"]["unexplained"][-1] = _PRIVATE
    save(sheet / "reports.json", reports)
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.score(sheet, save(tmp_path / "marks.json", marks), out)
    assert not out.exists()
