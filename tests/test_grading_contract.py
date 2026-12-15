"""Cross the batch, blind packet, grader and usage boundaries with only synthetic artifacts."""

import json

import pytest
from test_batch_plan import lab as dispatch_lab
from test_make_grading_packet import build, lab as grading_lab, rejected, sample, write

from scripts import compare_grades as compare
from triage.grading import check_coverage


@pytest.fixture
def system(dispatch_lab, grading_lab, monkeypatch):
    root = grading_lab
    monkeypatch.setattr(compare, "REPO", root)
    path = root / "scenarios/boutique_v4.yaml"
    (scenario,) = json.loads(path.read_bytes())
    write(path, [dict(scenario, id=sid) for sid in ("X", "Y", "Q")])
    return root, dispatch_lab[0], root / "results/holmes_batch/unit"


def judge(root, key, prompt):
    # Use precisely the wrapper shown in the generated grading instructions.
    fence = chr(96) * 3
    answer = json.loads(prompt.split(fence + "json\n")[1].split(fence)[0])
    assert list(answer) == ["packet_id", "runs"]
    assert all(link["packet_id"] == answer["packet_id"] for link in key.values())
    answer["runs"] = [
        {
            "run": code,
            "json_ok": False,
            "pass": True,
            "strict_pass": True,
            "extra": [],
            "extra_count": 0,
            "verdict": "通过",
            "causes": [
                dict(cause=cid, location="对", mechanism="对", fate="找到") for cid in link["cause_ids"]
            ],
        }
        for code, link in reversed(list(key.items()))
    ]
    path = root / "blind/judge.json"
    write(path, answer)
    return path


def refused(path, capsys):
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        compare.main([str(path)])
    assert exc.value.code == 2 and capsys.readouterr().out == ""


def test_budget_stop_before_second_dispatch_cannot_be_presented_as_one_of_one(system, capsys):
    root, run, folder = system
    with pytest.raises(SystemExit, match="limit reached"):
        run("--repeats", "3", "--max-starts", "1")
    rejected(root)
    assert run("--repeats", "3", "--max-starts", "3") == 0
    key, body = build(root)
    assert len(key) == 3 and all(link["plan_known"] for link in key.values())
    path = judge(root, key, body)
    capsys.readouterr()
    compare.main([str(path)])
    text = capsys.readouterr().out
    assert "runs 3  pass 3" in text and "X: 3/3" in text and "Historical coverage" not in text
    assert "unknown" in text  # Fake pilot supplied no token count.
    # An extension that could not launch leaves the published records unchanged.
    original = (folder / "runs.jsonl").read_bytes()
    with pytest.raises(SystemExit, match="limit reached"):
        run("--repeats", "4")
    assert (folder / "runs.jsonl").read_bytes() == original
    refused(path, capsys)


def test_shard_without_its_peer_cannot_supply_a_complete_packet(system, capsys):
    root, run, folder = system
    assert run("--scenarios", "X,Y", "--shard", "2/2") == 0
    rejected(root)
    assert run("--scenarios", "X,Y", "--shard", "1/2") == 0
    key, body = build(root)
    path = judge(root, key, body)
    compare.main([str(path)])
    assert "all-correct scenarios 2/2" in capsys.readouterr().out
    a, b = (folder / f"runs-shard{k}of2.jsonl" for k in (1, 2))
    left, right = a.read_bytes(), b.read_bytes()
    a.write_bytes(right)
    b.write_bytes(left)
    refused(path, capsys)


def test_shard_with_no_planned_jobs_does_not_need_a_file(system):
    root, run, _ = system
    assert run("--shard", "2/3") == 0
    key, _ = build(root)
    assert len(key) == 1 and key["X-A"]["plan_known"]


@pytest.mark.parametrize("case", ["receipt", "key", "cross-packet", "bare", "usage", "missing", "duplicate"])
def test_incompatible_grades_or_accounting_stop_before_any_summary(system, capsys, case):
    root, _, _ = system
    folder = sample(root, count=2)
    key, body = build(root)
    assert not any(link["plan_known"] for link in key.values())
    path = judge(root, key, body)
    answer = json.loads(path.read_bytes())
    compare.main([str(path)])
    assert "Historical coverage only" in capsys.readouterr().out
    if case == "receipt":
        answer.pop("packet_id")
    elif case == "bare":
        answer = answer["runs"]
    elif case == "key":
        key["Q-A"]["answer_sha256"] = "0" * 64
        write(path.with_name("blind_key.json"), key)
    elif case == "cross-packet":
        write(folder / "Q-r1.json", {"result": "different report"})
        other, _ = build(root, out="different")
        answer["packet_id"] = other["Q-A"]["packet_id"]
        assert answer["packet_id"] != key["Q-A"]["packet_id"]
    elif case == "usage":
        index = folder / "runs.jsonl"
        rows = [json.loads(line) for line in index.read_bytes().splitlines()]
        rows[0]["total_tokens"] = 42
        index.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
    elif case == "missing":
        answer["runs"].pop()
    else:
        answer["runs"][1] = answer["runs"][0]
    write(path, answer)
    refused(path, capsys)


@pytest.mark.parametrize("reps", [(1, 3), (2,), (1, 2, 10**12)])
def test_old_indices_must_cover_observable_repeats_without_expanding_cartesian_product(tmp_path, reps):
    with pytest.raises(ValueError, match="coverage"):
        check_coverage(tmp_path, [dict(scenario="X", repeat=n) for n in reps])
