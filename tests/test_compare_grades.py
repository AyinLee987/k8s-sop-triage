"""Minimal V4 packet and final-run indices. No reports, scenario files or external services."""

import json

import pytest

from scripts import compare_grades as cg
from triage.grading import validate_causes


def sample(repeats=2, *, manifest=True):
    key, rows, ledger = {}, [], []
    for rep, suffix in enumerate(("B", "A")[:repeats], 1):
        code = f"XX45-{suffix}"
        filename = f"results/holmes_batch/pilot-1/XX45-r{rep}.json"
        key[code] = {"tag": "pilot-1", "repeat": rep, "cluster": "test", "answer_file": filename}
        if manifest:
            key[code].update(cause_ids=["XX45#1", "XX45#2"], answer_sha256=f"{rep:064x}")
        rows.append(
            {
                "run": code,
                "id": f"pilot-1 XX45 r{rep}",
                "causes": [
                    {"cause": "XX45#1", "location": "对", "mechanism": "对", "fate": "找到"},
                    {"cause": "XX45#2", "location": "对", "mechanism": "如实未定", "fate": "找到"},
                ],
                "extra": [],
                "extra_count": 0,
                "pass": True,
                "strict_pass": False,
                "verdict": "通过",
                "json_ok": False,
                "note": "never echo this",
            }
        )
        ledger.append(
            {
                "scenario": "XX45",
                "repeat": rep,
                "cluster": "test",
                "answer_file": filename,
                "exit": 0,
                "total_tokens": rep * 110,
                "finish_reason": "stop",
            }
        )
    return key, rows, ledger


@pytest.fixture(autouse=True)
def sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(cg, "REPO", tmp_path)


def packet(key, rows, name="one"):
    path = cg.REPO / name / "grade.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(rows), encoding="utf-8")
    path.with_name("blind_key.json").write_text(json.dumps(key), encoding="utf-8")
    return path


def index(ledger, tag="pilot-1"):
    path = cg.REPO / "results" / "holmes_batch" / tag / "runs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in ledger), encoding="utf-8")
    return path


def reject(capsys, *paths):
    with pytest.raises(SystemExit) as exc:
        cg.main([str(p) for p in paths])
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "error" in captured.err and "never echo this" not in captured.err


def test_matches_runs_causes_and_manifests_by_id_without_opening_answer_files(capsys):
    key, rows, ledger = sample()
    a = packet(key, {"runs": rows})
    for item in key.values():
        item["answer_file"] = item["answer_file"].replace("/", "\\")
        item["cause_ids"].reverse()
    for row in rows:
        row.pop("id")  # Graders do not know the unblinded identifiers.
        row["causes"].reverse()
    b = packet(key, rows[::-1], "two")
    index(ledger[::-1])
    cg.main([str(a), str(b)])
    out = capsys.readouterr().out
    assert out.count("tokens per pass 165.00 (total 330)") == 2
    assert out.count("all-correct scenarios 1/1") == 2
    assert "cause cells agree 8/8" in out and "verdict agree 2/2" in out
    assert "retries" in out and "not reopened" in out and "never echo this" not in out


def test_legacy_coverage_warning_and_symmetric_cell_differences(capsys):
    key, rows, ledger = sample(manifest=False)
    a = packet(key, rows)
    rows[0]["causes"][1].update(location="没定", fate="位置没定")
    rows[0].update({"pass": False, "verdict": "部分"})
    b = packet(key, rows, "two")
    index(ledger)
    for left, right in ((a, b), (b, a)):
        cg.main([str(left), str(right)])
        out = capsys.readouterr().out
        assert "without cause_ids" in out and "cause cells agree 7/8" in out
        assert "XX45-B XX45#2 location" in out and "XX45-B XX45#2 fate" in out
        assert "tokens per pass 330.00" in out and "all-correct scenarios 0/1" in out


@pytest.mark.parametrize(
    "change", ["missing", "extra", "duplicate", "bad-key", "different-causes", "swapped"]
)
def test_invalid_second_grade_stops_both_summaries(capsys, change):
    key, rows, ledger = sample(manifest=False)
    a = packet(key, rows)
    if change == "missing":
        rows.pop()
    elif change == "extra":
        rows.append(dict(rows[0], run="XX45-C"))
    elif change == "duplicate":
        rows[1] = rows[0]
    elif change == "bad-key":
        key["XX45-A"] = key["XX45-B"]
    elif change == "swapped":
        key["XX45-A"], key["XX45-B"] = key["XX45-B"], key["XX45-A"]
        for row in rows:
            del row["id"]
    else:
        for row in rows:
            row["causes"].pop()
            row["strict_pass"] = True
    b = packet(key, rows, "two")
    index(ledger)
    reject(capsys, a, b)
    reject(capsys, b, a)


@pytest.mark.parametrize(
    "change", ["missing", "different", "invalid", "partial-manifest", "invalid-manifest"]
)
def test_mismatching_keys_stop_comparison(capsys, change):
    key, rows, ledger = sample()
    a = packet(key, rows)
    link = key["XX45-B"]
    if change == "missing":
        del link["answer_sha256"]
    elif change == "different":
        link["answer_sha256"] = "a" * 64
    elif change == "invalid":
        link["answer_sha256"] = "g" * 64
    elif change == "partial-manifest":
        del link["cause_ids"]
    else:
        link["cause_ids"] = [["XX45#1"]]
    b = packet(key, rows, "two")
    index(ledger)
    reject(capsys, a, b)


@pytest.mark.parametrize("target", ["key", "grade", "ledger"])
def test_duplicate_json_keys_rejected_at_any_level(target, capsys):
    key, rows, ledger = sample()
    a = packet(key, rows)
    path, field = {
        "key": (a.with_name("blind_key.json"), "XX45-A"),
        "grade": (a, "location"),
        "ledger": (index(ledger), "exit"),
    }[target]
    raw = path.read_text(encoding="utf-8")
    path.write_text(raw.replace(f'"{field}":', f'"{field}": null, "{field}":', 1), encoding="utf-8")
    reject(capsys, a)


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", "pilot-1 XX45 r2"),
        ("scenario", "XX46"),
        ("tag", "pilot-2"),
        ("repeat", True),
        ("answer_file", "XX45-r1.json"),
        ("pass", 1),
        ("json_ok", "true"),
        ("strict_pass", True),
        ("extra", [{}]),
        ("extra_count", False),
        ("verdict", "错"),
        ("verdict", "partial"),
        ("location", "正确"),
        ("mechanism", "-"),
        ("fate", ["找到"]),
        ("kind", "other"),
    ],
)
def test_invalid_labels(capsys, field, value):
    key, rows, ledger = sample()
    if field in ("location", "mechanism", "fate"):
        rows[0]["causes"][1][field] = value
    elif field == "kind":
        rows[0].update(
            {"pass": False, "verdict": "部分", "extra_count": 1, "extra": [{"object": "fake", "kind": value}]}
        )
    else:
        rows[0][field] = value
    index(ledger)
    reject(capsys, packet(key, rows))


def test_extra_disagreement_does_not_print_free_text(capsys):
    key, rows, ledger = sample()
    rows[0].update(
        {
            "pass": False,
            "verdict": "部分",
            "extra_count": 1,
            "extra": [{"object": "never echo this", "kind": "后台服务"}],
        }
    )
    a = packet(key, rows)
    rows[0]["extra"][0]["kind"] = "被拖累的上游"
    b = packet(key, rows, "two")
    index(ledger)
    cg.main([str(a), str(b)])
    out = capsys.readouterr().out
    assert "XX45-B extra objects or labels differ" in out and "never echo this" not in out


def test_wrong_position_placeholder_and_undecided_mechanism_are_valid(capsys):
    key, rows, ledger = sample()
    rows[0]["causes"][0].update(location="错", mechanism="-", fate="判给别处")
    rows[0]["causes"][1].update(mechanism="错", fate="机制没定")
    # The second location is correct, even though its mechanism is wrong.
    rows[0].update({"pass": False, "verdict": "部分"})
    index(ledger)
    cg.main([str(packet(key, rows))])
    assert "pass 1 (50.0%)" in capsys.readouterr().out


@pytest.mark.parametrize("change", ["repeat", "filename", "linked", "array"])
def test_malformed_packet_or_index_rejected(capsys, change, tmp_path):
    key, rows, ledger = sample()
    if change == "repeat":
        key["XX45-B"]["repeat"] = True
    if change == "filename":
        key["XX45-B"]["answer_file"] = "results/holmes_batch/pilot-1/../pilot-1/XX45-r1.json"
    a = packet(key, rows)
    path = index(ledger)
    if change == "linked":
        (tmp_path / "alias").hardlink_to(path)
    if change == "array":
        a.write_text(json.dumps(rows) + ', "other": []', encoding="utf-8")
    reject(capsys, a)


@pytest.mark.parametrize(
    "field,value",
    [
        ("scenario", "XX46"),
        ("repeat", True),
        ("tag", "pilot-2"),
        ("cluster", None),
        ("error", 0),
        ("record_only", True),
        ("exit", False),
        ("holmes_exit", 1),
        ("finish_reason", "length"),
        ("report_status", "incomplete_answer"),
        ("answer_file", "../XX45-r1.json"),
        ("total_tokens", True),
        ("total_tokens", -1),
        ("usage_incomplete", 1),
    ],
)
def test_invalid_final_record(capsys, field, value):
    key, rows, ledger = sample()
    ledger[0][field] = value
    index(ledger)
    reject(capsys, packet(key, rows))


@pytest.mark.parametrize("change", ["duplicate", "missing", "extra", "no_exit"])
def test_requires_exact_final_index_coverage(capsys, change):
    key, rows, ledger = sample()
    if change == "duplicate":
        ledger.append(ledger[0])
    elif change == "missing":
        ledger.pop()
    elif change == "extra":
        ledger.append(dict(ledger[0], repeat=3, answer_file="results/holmes_batch/pilot-1/XX45-r3.json"))
    else:
        del ledger[0]["exit"]
    index(ledger)
    reject(capsys, packet(key, rows))


@pytest.mark.parametrize("change", ["unknown", "null", "incomplete", "zero_passes"])
def test_does_not_impute_unknown_usage_or_fake_passes(capsys, change):
    key, rows, ledger = sample()
    if change == "unknown":
        del ledger[0]["total_tokens"]
    elif change == "null":
        ledger[0]["total_tokens"] = None
    elif change == "incomplete":
        ledger[0]["usage_incomplete"] = True
    else:
        for row in rows:
            row.update(
                {
                    "pass": False,
                    "verdict": "部分",
                    "extra_count": 1,
                    "extra": [{"object": "fake", "kind": "后台服务"}],
                }
            )
    index(ledger)
    cg.main([str(packet(key, rows))])
    out = capsys.readouterr().out
    expected = "n/a (zero passes) (total 330)" if change == "zero_passes" else "unknown (total unknown)"
    assert f"tokens per pass {expected}" in out


def test_distinct_tags_can_both_have_repeat_one(capsys):
    key, rows, ledger = sample()
    index(ledger[:1])
    file = "results/holmes_batch/pilot+2/XX45-r1.json"
    index([dict(ledger[1], repeat=1, answer_file=file)], "pilot+2")
    key["XX45-A"].update(tag="pilot+2", repeat=1, answer_file=file)
    rows[1]["id"] = "pilot+2 XX45 r1"
    cg.main([str(packet(key, rows))])
    assert "tokens per pass 165.00 (total 330)" in capsys.readouterr().out


@pytest.mark.parametrize("tag", ["../pilot-1", r"..\pilot-1", "pilot.", "PILOT-1", ""])
def test_invalid_or_aliased_tag_rejected_before_ledger_access(monkeypatch, capsys, tag):
    key, rows, _ = sample()
    key["XX45-A"].update(tag=tag, answer_file=f"results/holmes_batch/{tag}/XX45-r2.json")
    rows[1].pop("id")
    monkeypatch.setattr(cg, "tokens", lambda *_: pytest.fail("unsafe ledger access"))
    reject(capsys, packet(key, rows))


def test_shared_validator_accepts_minimal_unscored_rows_and_excel_suffixes():
    rows = [{"run": "XX45-AA", "causes": [{"cause": "XX45#1"}]}]
    validate_causes(rows, {"XX45-AA": {"cause_ids": ["XX45#1"]}})


@pytest.mark.parametrize(
    "change", ["duplicate", "gap", "unrelated", "partial", "manifest", "missing", "wrong-code"]
)
def test_shared_validator_requires_complete_sets(change):
    key, rows, _ = sample(manifest=change == "manifest")
    if change == "partial":
        rows[0]["causes"].pop()
    elif change == "manifest":
        for row in rows:
            row["causes"].pop()
    elif change == "missing":
        rows.pop()
    elif change == "wrong-code":
        rows[1]["run"] = "XX45-B"
    else:
        for row in rows:
            row["causes"][1]["cause"] = {"duplicate": "XX45#1", "gap": "XX45#3", "unrelated": "XX46#2"}[
                change
            ]
    with pytest.raises(ValueError):
        validate_causes(rows, key)
