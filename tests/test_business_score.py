"""Keep incomplete attempts in the denominator. Local answers must never reach a reviewer."""

import json

import pytest
from test_business_faults import _flow, _result

from experiments.business import lab, score


@pytest.fixture
def run(tmp_path):
    tasks = {case: {"rpc": lab._evidence(_flow(case)), "checks": _result(case).checks} for case in lab.CASES}
    root = tmp_path / "batch"
    lab.export(tasks, root)
    out = tmp_path / "submissions"
    out.mkdir()
    mapping = {}
    for ticket, answer in score.read(root / "private/answers.json")["answers"].items():
        case = answer["case"]
        mapping[case] = ticket
        events = tasks[case]["rpc"]
        reply = {
            "object": answer["object"],
            "mechanism": answer["mechanism"],
            "limitations": "RPC only",
            "events": [5 if case == "B01" else 6, len(events)],
        }
        (out / f"{ticket}.json").write_text(json.dumps(reply), encoding="utf8")
    return root, out, mapping


def test_joint_and_missing_denominator(run):
    root, out, ids = run
    assert score.score(root, out)["joint"] == 5
    (out / f"{ids['B01']}.json").unlink()
    (out / f"{ids['B02']}.json").write_text("bad", encoding="utf8")
    summary = score.score(root, out)
    assert summary["total"] == 5 and summary["missing"] == 1
    assert summary["valid"] == summary["joint"] == 3


@pytest.mark.parametrize(
    "refs,valid",
    [([2, 8], True), ([6, 9], False), ([6, 8, 8], False), ([True, 6, 8], False), (list(range(1, 9)), True)],
)
def test_evidence_cannot_be_guessed_by_repeating_or_citing_everything(run, refs, valid):
    root, out, ids = run
    path = out / f"{ids['B02']}.json"
    path.write_text(json.dumps({**score.read(path), "events": refs}), encoding="utf8")
    stats = score.score(root, out)
    row = stats["results"][ids["B02"]]
    assert row["valid"] == valid and not row["evidence"] and not row["joint"]
    assert stats["joint"] == 4


def test_mismatched_task_or_extra_file_rejected(run):
    root, out, ids = run
    other = out / "unexpected.json"
    other.touch()
    with pytest.raises(ValueError):
        score.score(root, out)
    other.unlink()
    (root / "tasks" / ids["B01"] / "task.json").write_bytes(
        (root / "tasks" / ids["B02"] / "task.json").read_bytes()
    )
    with pytest.raises(RuntimeError):
        score.score(root, out)
