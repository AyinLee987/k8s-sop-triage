"""No catalog access after launch, even if the catalog changes during a synthetic paid call."""

import json
import sys
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_observation_integrity import observe

from scripts import holmes_batch as batch
from triage import boutique_noise, lifecycle, remediate, symptom_scope

CATALOG = [
    {"id": "old_oomkill", "blame_keywords": ["ShipPER", "unused", "oom"]},
    {"id": "failing_job", "blame_keywords": ["Job", "STATS"]},
    {"id": "unrelated_rollout", "blame_keywords": ["rollout"]},
]
ANSWER = "SHIPPER stats ROLLOUT job OOM"


def save(path, catalog):
    path.write_text(json.dumps({"noises": catalog}), encoding="utf8")


@pytest.fixture
def trial(tmp_path, monkeypatch):
    out = tmp_path / "results/holmes_batch/unit"
    source = tmp_path / "noise.yaml"
    save(source, CATALOG)
    reads, pilots = [], []
    cases = [{"id": "X", "answer": {}}, {"id": "Y", "app": "boutique", "answer": {}}]
    stats = observe()
    info = SimpleNamespace(out=out, source=source, pilots=pilots, reads=reads, change=None)

    def load(ids=None):
        reads.append((len(pilots), len(list((out / ".batch/starts").glob("*.json")))))
        if info.change == "missing" and pilots:
            raise FileNotFoundError("catalog unavailable after launch")
        return lifecycle.load_noises(ids, path=source)

    def process(cmd, **kwargs):
        assert Path(cmd[1]).name == "holmes_pilot.py"
        path = Path(cmd[cmd.index("--out") + 1])
        assert path.is_relative_to(out)
        pilots.append((cmd[2], cmd[cmd.index("--noise") + 1]))
        result = {"result": ANSWER, "total_tokens": 17, "num_llm_calls": 1}
        if cmd[2] == "Y":
            result.update(
                before=stats, prompt_version="v2", prompt=symptom_scope.MARKER + remediate.describe(stats)
            )
        path.write_text(json.dumps(result), encoding="utf8")
        if info.change == "replace":
            save(source, [dict(item, blame_keywords=["rewritten"]) for item in CATALOG])
        return SimpleNamespace(returncode=0)

    def run(mode, ids="X", repeats=1):
        monkeypatch.setattr(
            sys,
            "argv",
            ["batch", "--tag", "unit", "--scenarios", ids, "--repeats", str(repeats), "--noise", mode],
        )
        return batch.main()

    monkeypatch.setattr(batch, "REPO", tmp_path)
    monkeypatch.setenv("LLM_MODEL", "synthetic")
    monkeypatch.setenv("ADMIN_CONTEXT", "test")
    monkeypatch.setattr(batch, "load_scenarios", lambda **_: cases)
    monkeypatch.setattr(batch, "load_noises", load)
    monkeypatch.setattr(batch.subprocess, "run", process)
    info.run = run
    return info


def published(trial):
    rows = [json.loads(line) for line in (trial.out / "runs.jsonl").read_bytes().splitlines()]
    assert len(rows) == len(trial.pilots)
    for row in rows:
        assert row["total_tokens"] == 17 and not row.get("error")
        answer = trial.out / f"{row['scenario']}-r{row['repeat']}.json"
        assert json.loads(answer.read_bytes())["result"] == ANSWER
        receipt = trial.out / ".batch/starts" / (row["dispatch"] + ".json")
        assert json.loads(receipt.read_bytes())["state"] == "success"
    return rows


@pytest.mark.parametrize("mode", ["", "none"])
def test_no_noise_skips_catalog_entirely(trial, mode):
    assert trial.run(mode) == 0
    [row] = published(trial)
    assert row["grade"]["noise_named"] == [] and trial.reads == []


@pytest.mark.parametrize("change", ["missing", "replace"])
def test_paid_answer_published_with_original_keyword_spelling_and_order(trial, change):
    trial.change = change
    assert trial.run("failing_job,old_oomkill") == 0
    [row] = published(trial)
    assert row["grade"]["noise_named"] == ["Job", "STATS", "ShipPER", "oom"]
    assert trial.reads == [(0, 0)]


def test_mixed_draws_across_repeats_share_one_prelaunch_catalog(trial):
    assert trial.run("random", "X,Y", repeats=4) == 0
    rows = published(trial)
    assert len(rows) == 8
    for row, (sid, arg) in zip(rows, trial.pilots, strict=True):
        ids = boutique_noise.choose("random", sid, row["repeat"], CATALOG, boutique=sid == "Y")
        assert sid == row["scenario"] and ids == row["noise"] == arg.split(",")
        expected = [
            k
            for name in ids
            for item in CATALOG
            if item["id"] == name
            for k in item["blame_keywords"]
            if k != "unused"
        ]
        assert row["grade"]["noise_named"] == expected
    assert trial.reads == [(0, 0)]


@pytest.mark.parametrize("value", ["Job", None, ["Job", 3], [True], {"Job": 1}, [""], ["  "]])
def test_invalid_selected_keywords_fail_before_any_reservation(trial, value):
    catalog = deepcopy(CATALOG)
    catalog[1]["blame_keywords"] = value
    save(trial.source, catalog)
    with pytest.raises(SystemExit):
        trial.run("old_oomkill,failing_job")
    assert not trial.pilots and not list((trial.out / ".batch/starts").glob("*.json"))


@pytest.mark.parametrize("ids", [None, ["old_oomkill"]])
def test_duplicate_catalog_id_is_never_silently_overwritten(tmp_path, ids):
    path = tmp_path / "duplicates.yaml"
    save(path, [*CATALOG, dict(CATALOG[0], blame_keywords=["changed"])])
    with pytest.raises(ValueError):
        lifecycle.load_noises(ids, path=path)


def test_direct_grade_keeps_explicit_id_order(trial):
    result = batch.grade(ANSWER, {}, ["failing_job", "old_oomkill"])
    assert result["noise_named"] == ["Job", "STATS", "ShipPER", "oom"]


def test_unselected_keywords_do_not_block_a_valid_job(trial):
    catalog = deepcopy(CATALOG)
    catalog[2]["blame_keywords"] = [False]
    save(trial.source, catalog)
    assert trial.run("old_oomkill") == 0
    [row] = published(trial)
    assert row["grade"]["noise_named"] == ["ShipPER", "oom"]
    assert trial.reads == [(0, 0)]


def test_direct_grade_with_no_noise_does_not_read_a_catalog(trial):
    assert batch.grade(ANSWER, {})["noise_named"] == []
    assert batch.grade(ANSWER, {}, [])["noise_named"] == []
    assert trial.reads == []


@pytest.mark.parametrize(
    "contents",
    ["[unclosed", "", "[]", "noises: null", "noises: [{}]", "noises: [true]", "noises: [{id: '  '}]"],
)
def test_unreadable_or_ambiguous_catalog_stops_before_start(trial, contents):
    trial.source.write_text(contents, encoding="utf8")
    with pytest.raises(SystemExit):
        trial.run("random")
    assert trial.reads == [(0, 0)]
    assert not trial.pilots and not (trial.out / ".batch/plan.json").exists()


def test_missing_catalog_is_irrelevant_for_an_explicitly_empty_draw(tmp_path):
    path = tmp_path / "absent.yaml"
    assert lifecycle.load_noises([], path) == []
    with pytest.raises(ValueError, match="cannot read noise catalog"):
        lifecycle.load_noises(path=path)
