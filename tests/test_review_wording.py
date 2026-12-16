"""Blindly grade isolated wording previews from fabricated reports and tool conversations."""

import json
from copy import deepcopy

import pytest
from test_log_coverage import page, record
from test_redirect_review import SENTENCE, example
from test_reported_series import EXPLAINS, ROW, root
from test_trajectory_draft import limited, load, prepare_one, save
from test_trajectory_review import sidecar_record

from scripts import review_pairs as pairs
from scripts import trajectory_review as review
from triage.reviewer import propose

_OVERVIEW = "Overall report text retained for grading"
_HIDDEN = "private-grading-marker"


def _mixed():
    """Baseline qualifies the sidecar claim. Wording corrects a different claim's median."""
    raw = sidecar_record()
    report = json.loads(raw["result"])
    report["root_causes"].append(root(grades=[_HIDDEN], source=_HIDDEN))
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report, ensure_ascii=False)
    return raw


def _views(sheet, ticket):
    row = load(sheet / "private.json")["runs"][ticket]
    answers = load(sheet / "reports.json")["answers"]
    codes = {"original": row["original"], **{k: v["code"] for k, v in row["arms"].items()}}
    return {name: answers[code]["report"] for name, code in codes.items()}


def test_wording_and_baseline_apply_their_own_edits_to_the_same_original(tmp_path):
    raw = _mixed()
    src, batch, spec = prepare_one(tmp_path, raw)
    ticket = spec.parent.name
    replies, external, sheet = tmp_path / "replies", tmp_path / "external", tmp_path / "blind"
    replies.mkdir()
    task = load(batch / "packets" / f"{ticket}.json")
    save(replies / f"{ticket}.json", propose(task))
    review.reconcile(src, batch, replies, external)
    assert (
        pairs.main(
            [
                "prepare",
                str(batch),
                "--wording",
                "--source",
                str(src),
                "--reconciled",
                f"reviewer={external}",
                "--out",
                str(sheet),
            ]
        )
        == 0
    )
    row = load(sheet / "private.json")["runs"][ticket]
    views = _views(sheet, ticket)
    assert set(views) == {"original", "baseline", "wording", "reviewer"}
    assert views["reviewer"] == views["baseline"] != views["original"]
    assert row["arms"]["reviewer"]["code"] == row["arms"]["baseline"]["code"]
    assert len(load(sheet / "reports.json")["answers"]) == 3
    assert views["baseline"]["root_causes"][1]["mechanism"] == "unknown"
    assert views["original"]["root_causes"][1]["mechanism"] == "cpu"
    assert views["baseline"]["root_causes"][3]["explains"] == EXPLAINS
    expected = deepcopy(views["original"])
    assert expected["root_causes"][3]["explains"] == EXPLAINS
    expected["root_causes"][3]["explains"] = "所列 7 笔样本的中位数为 160 毫秒 … 用户侧下单中位 241ms"
    assert views["wording"] == expected
    public = json.dumps(load(sheet / "reports.json"), ensure_ascii=False)
    for token in (
        ticket,
        _HIDDEN,
        ROW,
        "incident.json",
        "baseline",
        "reviewer",
        "wording",
        "series_median",
        "evidence_calls",
        "observed_pod_limits",
        "next_check",
        "edits",
        "before",
        "after",
        "grades",
        "source",
        "packet_digest",
        "replacement",
        "record_digest",
    ):
        assert token not in public
    assert load(src) == raw


def test_default_stays_compact_and_does_not_reserve_external_wording_name(tmp_path):
    src, batch, spec = prepare_one(tmp_path, example(explanation=_OVERVIEW))
    sheet, empty = tmp_path / "blind", tmp_path / "external"
    empty.mkdir()
    pairs.prepare(batch, sheet, source=src, reconciled={"wording": empty})
    row = load(sheet / "private.json")["runs"][spec.parent.name]
    assert row["arms"]["wording"]["state"] == "missing"
    for answer in load(sheet / "reports.json")["answers"].values():
        report = answer["report"]
        assert "explanation" not in report
        assert all("explains" not in claim for claim in report["root_causes"])
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, out, source=src, wording=True, reconciled={"wording": empty})
    assert not out.exists()


@pytest.mark.parametrize("evidence", [False, True])
def test_unflagged_prose_has_its_own_pair_and_both_grade_directions_count(tmp_path, evidence):
    src, batch, sheet, out = [tmp_path / name for name in ("src", "batch", "blind", "scored")]
    src.mkdir()
    records = [
        limited(),
        example(explanation=_OVERVIEW),
        record([page()]),
        {"result": "not a report"},
        {"record_only": True},
    ]
    for i, raw in enumerate(records, 1):
        save(src / f"FL01-r{i}.json", raw)
    review.prepare(src, batch)
    pairs.prepare(batch, sheet, source=src, wording=True, tool_evidence=evidence)
    key = load(sheet / "private.json")
    assert key["version"] == (2 if evidence else 1)
    rows = {r["source"]: r for r in key["runs"].values()}
    reports = load(sheet / "reports.json")["answers"]
    marks = load(sheet / "grades.json")
    assert set(marks["grades"]) == set(reports) and len(reports) == 5
    assert all(value is None for value in marks["grades"].values())
    for i, state in enumerate(("changed", "changed", "unchanged", "abstain", "record_only"), 1):
        row = rows[f"FL01-r{i}.json"]
        assert ("tool_evidence" in row) is evidence
        arm = row["arms"]["wording"]
        assert arm["received"] is True and arm["request_reserved"] is False
        assert arm["proposed"] is (state == "changed") and arm["state"] == state
        if i > 3:
            assert arm["code"] is row["original"] is None
            continue
        assert row["arms"]["baseline"]["code"] == row["original"]
        marks["grades"][row["original"]] = i != 1
        if i == 3:
            assert arm["code"] == row["original"]
            continue
        assert arm["code"] != row["original"]
        marks["grades"][arm["code"]] = i == 1
        old, new = reports[row["original"]]["report"], reports[arm["code"]]["report"]
        if i == 1:
            assert row["state"] == "no_flags"
            assert old["not_causes"][0]["why"] == "日志无错误"
            assert new["not_causes"][0]["why"] == "日志展示不全（未展示的行中是否有报错仍待核实）"
        else:
            assert old["explanation"] == new["explanation"] == _OVERVIEW
            assert old["root_causes"][0]["explains"] == SENTENCE
            assert "未核实逐笔跳转" in new["root_causes"][0]["explains"]
    grades = save(tmp_path / "marks.json", marks)
    summary = pairs.score(sheet, grades, out, first_errors=sheet / "first-errors.json")
    stats = summary["arms"]["wording"]
    assert (stats["fixed"], stats["regressed"], stats["paired"], stats["changed"]) == (1, 1, 3, 2)
    assert stats["requests_reserved"] == stats["requests_unknown"] == 0
    assert summary["arms"]["baseline"]["changed"] == 0
    assert (out / "tool-localization.json").exists() is evidence


def test_source_is_mandatory_for_wording_even_with_a_complete_review_batch(tmp_path):
    _, batch, _ = prepare_one(tmp_path, limited())
    sheet = tmp_path / "invalid"
    with pytest.raises(ValueError):
        pairs.prepare(batch, sheet, wording=True)
    with pytest.raises(SystemExit) as exc:
        pairs.main(["prepare", str(batch), "--wording", "--out", str(sheet)])
    assert exc.value.code == 2 and not sheet.exists()


@pytest.mark.parametrize("damage", ["source", "missing", "hidden_missing", "replacement", "calls", "summary"])
def test_missing_or_corrupt_evidence_never_creates_an_evaluation_sheet(tmp_path, capsys, damage):
    src, batch, spec = prepare_one(tmp_path, limited())
    out = tmp_path / "invalid"
    summary = batch / "local/summary.json"
    if damage == "source":
        save(src, dict(load(src), prompt=_HIDDEN))
    elif damage in ("missing", "hidden_missing"):
        spec.unlink()
        if damage == "hidden_missing":
            save(summary, dict(load(summary), wording_notes=0))
    elif damage == "summary":
        save(summary, dict(load(summary), wording_notes=True))
    else:
        plan = load(spec)
        plan["edits"][0][damage] = [True] if damage == "calls" else _HIDDEN
        save(spec, plan)
    with pytest.raises(SystemExit) as exc:
        pairs.main(["prepare", str(batch), "--source", str(src), "--wording", "--out", str(out)])
    assert exc.value.code == 2 and not out.exists()
    captured = capsys.readouterr()
    assert _HIDDEN not in captured.out + captured.err and str(src) not in captured.err


def test_non_text_explanations_do_not_turn_into_visible_metadata(tmp_path):
    raw = sidecar_record()
    report = json.loads(raw["result"])
    report["explanation"] = {"private": _HIDDEN}
    report["root_causes"][0]["explains"] = [_HIDDEN]
    raw["result"] = raw["messages"][-1]["content"] = json.dumps(report)
    src, batch, spec = prepare_one(tmp_path, raw)
    sheet = tmp_path / "blind"
    pairs.prepare(batch, sheet, source=src, wording=True)
    for view in _views(sheet, spec.parent.name).values():
        assert "explanation" not in view and "explains" not in view["root_causes"][0]
        assert _HIDDEN not in json.dumps(view)
