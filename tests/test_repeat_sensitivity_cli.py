"""Run the learning audit on temporary grades and indices. No answer bodies exist."""

import json

import pytest
from test_make_grading_packet import write

from scripts import compare_grades, review_audit
from scripts import repeat_sensitivity as audit


@pytest.fixture
def cohort(tmp_path, monkeypatch):
    monkeypatch.setattr(compare_grades, "REPO", tmp_path)
    monkeypatch.setattr(review_audit, "GRADES", tmp_path / "grades")
    key, grades, rows = {}, [], []
    tag = review_audit.DEFAULT.name
    batch = tmp_path / "results" / "holmes_batch" / tag
    batch.mkdir(parents=True)
    for i, name in enumerate(review_audit.FILES):
        sid = name.split("-")[0]
        rep = i % 3 + 1
        code = f"{sid}-{'BCA'[rep - 1]}"
        cluster = f"private-node-{i % 3}"
        path = f"results/holmes_batch/{tag}/{name}"
        key[code] = {"tag": tag, "cluster": cluster, "repeat": rep, "answer_file": path}
        passed = rep != 2
        grades.append(
            {
                "run": code,
                "id": f"{tag} {sid} r{rep}",
                "pass": passed,
                "strict_pass": passed,
                "json_ok": True,
                "extra": [],
                "extra_count": 0,
                "verdict": "通过" if passed else "部分",
                "causes": [
                    {
                        "cause": f"{sid}#1",
                        "location": "对",
                        "mechanism": "对" if passed else "错",
                        "fate": "找到" if passed else "机制没定",
                    }
                ],
            }
        )
        rows.append(
            {
                "scenario": sid,
                "cluster": cluster,
                "repeat": rep,
                "answer_file": path,
                "exit": 0,
                "frame": "prod",
                "metrics": False,
                "prompt_version": "v4",
                "noise": [],
                "total_tokens": rep,
            }
        )
    write(review_audit.GRADES / "blind_key.json", key)
    write(review_audit.GRADES / "grades_final.json", {"runs": grades[::-1]})
    index = batch / "runs.jsonl"
    return index, rows, tmp_path / "audit.json"


def _index(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")


def test_cli_binds_repeats_by_private_key_and_only_emits_aggregates(cohort, capsys):
    path, rows, out = cohort
    _index(path, rows[::2] + rows[1::2])
    audit.main(["--out", str(out)])
    original = out.read_bytes()
    result = json.loads(original)
    assert result["runs"] == 24 and result["all_correct"] == 0 and result["total_tokens"] == 48
    assert result["repeat"]["ascending"]["tokens"] == 24
    assert result["cluster_sizes_by_repeat"] == [[0, 0, 8], [0, 8, 0], [8, 0, 0]]
    assert result["self_comparison"]["question"]["right_only_max"] == 8
    assert result["self_comparison"]["question_and_cluster"]["right_only_max"] == 0
    assert json.loads(capsys.readouterr().out)["total_tokens"] == 48
    assert not any(word in original for word in (b"private", b"FL02", b".json", b"v4-learn"))
    with pytest.raises(SystemExit):
        audit.main(["--out", str(out)])
    assert out.read_bytes() == original


@pytest.mark.parametrize(
    "change",
    [
        {"cluster": "different-private-node"},
        {"usage_incomplete": True},
        {"total_tokens": None},
        {"frame": "none"},
        {"metrics": True},
        {"prompt_version": "v3"},
        {"noise": ["private"]},
        {"repeat": 2},
        {"answer_file": "wrong-private-file"},
    ],
)
def test_one_mismatched_record_invalidates_the_whole_cohort(cohort, change, capsys):
    path, rows, out = cohort
    rows[0].update(change)
    _index(path, rows)
    with pytest.raises(SystemExit) as exc:
        audit.main(["--out", str(out)])
    stream = capsys.readouterr()
    assert exc.value.code == 2 and not out.exists()
    assert stream.out == "" and "private" not in stream.err
