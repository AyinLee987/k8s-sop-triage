"""Reproduce published author inputs and actions, not fresh model decisions."""

from collections import Counter
from pathlib import Path

from experiments.business import demo, intervention, lab, repair, timeline
from experiments.business.timeline_session import Exchange, _read
from triage import timeline_review


def test_recorded_autonomous_steps_and_unaided_review(tmp_path):
    record = _read(Path(__file__).with_name("fixtures") / "timeline_authors.json")
    assert timeline._digest(record) == "b6fa6d35c9ab3cacb6440e5cf3efe949f75c5d44a2c48143222e28e47629b4f4"
    batch = tmp_path / "batch"
    lab.export(demo.fixtures(), tmp_path / "source")
    assert timeline.build(tmp_path / "source", batch, record["seed"]) == 15
    answer = batch / "private" / "answers.json"
    answer.rename(tmp_path / "sealed")
    names = sorted(p.name for p in (batch / "tasks").iterdir())
    attempts = tmp_path / "original"
    by_step = [Counter() for _ in range(5)]
    for i, group in enumerate(record["groups"]):
        manager = Exchange(batch, tmp_path / str(i), names[i * 5 : i * 5 + 5])
        pages = [manager.start()]
        for j, commands in enumerate(group["rounds"]):
            for label, draft in commands.items():
                current = pages[-1]
                record_so_far = current["tickets"][label]
                task = {
                    **current["protocol"],
                    "session": record_so_far["session"],
                    "as_of": record_so_far["as_of"],
                }
                assert timeline_review.pending(task, record_so_far["history"], draft) == {
                    "state": "clear",
                    "step": None,
                    "issue": None,
                }
            by_step[j].update(row["op"] for row in commands.values())
            pages.append(manager.accept(j + 1, commands))
        assert [timeline._digest(page) for page in pages] == group["pages"]
        assert manager.finish(5, attempts) == pages[-1]
        assert group["self_review"] == {k: {"decision": "keep"} for k in manager.names}
    assert by_step == [
        {"ledger": 15},
        {"trace": 15},
        {"key": 6, "retries": 6, "capture": 3},
        {"activity": 15},
        {"submit": 15},
    ]
    for mode in ("closed", "fork"):
        report = intervention.run(batch, attempts, tmp_path / mode, allow_branch=mode == "fork")
        assert report == {"states": {"keep": 15}, "issues": {}, "branch_queries": 0}
        assert repair.fingerprint(attempts) == repair.fingerprint(tmp_path / mode / "attempts")
    (tmp_path / "sealed").rename(answer)
    scores = timeline.score(batch, attempts)
    assert all(
        scores[key] == 15 for key in ("valid", "paid", "latest", "object", "mechanism", "evidence", "joint")
    )
    assert scores["queries"] == 60
    assert scores["overclaim"] == scores["false_alarm"] == scores["missing"] == 0
    for mode in ("closed", "fork"):
        comparison = repair.compare(batch, attempts, tmp_path / mode, scorer=timeline.score)
        assert comparison["corrected"] == comparison["regressed"] == 0
        assert comparison["kept_correct"] == 15
