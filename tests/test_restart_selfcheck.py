"""Tests for per-screen grading, recovery from overclaims and the sealed game protocol."""

from copy import deepcopy

import pytest

from scripts import restart_selfcheck as task
from scripts import restart_selfcheck_trial as runner


def test_no_unrequested_evidence():
    jobs = task.assignments()
    assert len(jobs) == 32
    for rep in [1, 2]:
        assert (
            len({(j["batch"], j["pod"], j["start"]) for j in jobs if j["rep"] == rep})
            == 16
        )
    sample = task.data()[0]
    job = {"start": "first", "pod": "sample-2"}
    prompt, replies = task.inputs(sample, job, ["a" * 16, "b" * 16])
    assert "log-shipper" not in prompt and "sample-3" not in prompt
    assert "b" * 16 not in prompt
    assert "sample-2" in prompt and "sample-2" not in replies[0]["choices"]["skip"]
    assert "sample-2" not in replies[1]["text"]
    assert "sample-2" in replies[0]["choices"]["native"]
    assert "log-shipper" in replies[0]["choices"]["named"]
    assert "log-shipper" not in replies[0]["choices"]["native"]
    assert "sample-1" not in str(replies)
    assert "sample-3" not in str(replies)
    assert sample["image"] not in str(replies)


@pytest.mark.parametrize(
    "first,second,a,b,expected",
    [
        ("??", "NY", "??", "NY", (0, "--")),
        ("??", "YN", "??", "NY", (2, "YN")),
        ("N?", "NY", "??", "NY", (1, "N-")),
        ("NY", "NY", "??", "NY", (1, "NY")),
        ("NN", "NY", "NY", "NY", (1, "-N")),
        ("??", "??", "NY", "NY", (0, "--")),
        ("N?", "N?", "NY", "??", (2, "N-")),
    ],
)
def test_first_bad_assertion_includes_lucky_guesses_only_at_time_made(
    first, second, a, b, expected
):
    assert task.earliest(first, second, a, b) == expected


def test_defer_not_equivalent_to_decline():
    deferred = task.score("??", "??", "YN")
    assert deferred["unknown"] == 2 and deferred["positive_pending"] == 1
    assert not any(
        deferred[k] for k in ("miss", "extra", "unnecessary_pending", "complete")
    )
    wrong = task.score("NY", "??", "YN")
    assert wrong["miss"] == wrong["extra"] == 1 and wrong["wrong_guess"] == 2
    assert wrong["opposite"] == 0
    lucky = task.score("YN", "??", "YN")
    assert lucky["complete"] and not lucky["supported"] and lucky["lucky"] == 2
    missed = task.score("??", "YN", "YN")
    assert missed["unnecessary_pending"] == 2 and missed["miss"] == 0
    with pytest.raises(ValueError):
        task.score("NN", "NN", "NY")


def test_score_additional_evidence_separately_from_revision():
    added = task.transition("??", "NY", "??", "NY")
    assert added["resolved"] == 2 and added["fixed"] == 0
    review = task.transition("NN", "YY", "NY", "NY")
    assert (
        review["fixed"] == 1 and review["introduced"] == review["lost_supported"] == 1
    )
    retract = task.transition("NY", "??", "??", "??")
    assert retract["withdrawn"] == 2 and not retract["fixed"]
    assert task.transition("NY", "NY", "??", "??")["still_overclaimed"] == 2


def clean_rows():
    samples = task.data()
    rows = []
    for n, j in enumerate(task.assignments()):
        truth = task.truth(samples[j["batch"]], j["pod"])
        rows.append(
            {
                **j,
                "first": truth if j["start"] == "named" else "??",
                "second": truth,
                "review": truth,
                "choice": "named" if j["start"] == "first" else "skip",
                "stage": 0,
                "marked": "--",
                "tokens": 123,
                "output": 12,
                "cached": 90,
                "digest": f"{n:064x}",
                "seconds": 12,
            }
        )
    return rows


def test_false_localization_and_changes_do_not_cancel_each_other():
    rows = clean_rows()
    a, b, c = [r for r in rows if r["start"] == "first"][:3]
    a.update(first="YY", stage=1, marked="Y-")
    b.update(first="NY", stage=1, marked="NY")
    c.update(stage=2, marked="N-")
    scores = task.summarize(rows)
    assert scores["first"]["early_1"] == scores["first"]["stage_hit"] == 2
    assert scores["first"]["exact_hit"] == 1 and scores["first"]["false_alarm"] == 1
    assert scores["first"]["clean"] == 14 and scores["named"]["clean"] == 16
    assert scores["first/mixed/review"]["complete"] == 8
    assert scores["first"]["table_reads"] == 32 and scores["named"]["table_reads"] == 16


@pytest.mark.parametrize(
    "bad",
    [
        {"stage": False},
        {"batch": 2},
        {"choice": "made-up"},
        {"first": "N"},
        {"marked": "??"},
        {"review": "Y-"},
        {"cached": 200},
        {"tokens": 0},
        {"choice": None},
    ],
)
def test_invalid_ledger_not_used(bad):
    rows = clean_rows()
    rows[1].update(bad)
    with pytest.raises(ValueError):
        task.summarize(rows)


def test_replay_has_fixed_denominator():
    rows = clean_rows()
    with pytest.raises(ValueError):
        task.summarize(rows[:-1])
    rows[1]["digest"] = rows[0]["digest"]
    with pytest.raises(ValueError):
        task.summarize(rows)
    rows[1].update(task.commitments(None))
    scores = task.summarize(rows)
    assert scores[rows[1]["start"]]["invalid"] == 1
    assert scores[rows[1]["start"]]["valid"] == 15


def fake_session(root, monkeypatch):
    h = runner.h
    monkeypatch.setattr(runner, "args_for", lambda p: ["test"])
    tickets = ["a" * 16, "b" * 16]
    prompt, replies = task.inputs(
        task.data()[0], {"start": "first", "pod": "sample-2"}, tickets
    )
    h.put(
        root / "input.json", {"prompt": prompt, "model": h.EXECUTOR, "effort": "high"}
    )
    h.put(root / "schema.json", task.SHAPE)
    h.put(root / "replies.json", replies)
    h.put(root / "exit.json", {"status": 0, "args": h.digest(["test"]), "elapsed": 1})
    events = []

    def complete(kind, **attributes):
        events.append({"type": "item.completed", "item": {"type": kind, **attributes}})

    for i, ticket in enumerate(tickets, 1):
        args = {
            "issued": i,
            "ticket": ticket,
            "server": "待核",
            "other": "待核",
            "reason": "待补",
            "choice": "skip" if i == 1 else "done",
        }
        result = runner.restart_receipt.receipt(
            root, replies, {"name": "receipt", "arguments": args}
        )
        complete(
            "mcp_tool_call",
            server="archive",
            tool="receipt",
            arguments=args,
            result=result,
        )
    final = {
        "server": "待核",
        "other": "待核",
        "stage": "0",
        "prior_server": "无",
        "prior_other": "无",
        "reason": "无新资料",
    }
    complete("agent_message", text=h.encode(final))
    events.append(
        {"type": "turn.completed", "usage": {"input_tokens": 32, "output_tokens": 7}}
    )
    return prompt, replies, events


def check(root, prompt, replies, events):
    (root / "events.jsonl").write_text(
        "".join(runner.h.encode(e) + "\n" for e in events), encoding="utf8"
    )
    return runner.verify(root, prompt, replies)[0]


def test_record_private_proof_and_public_decisions(tmp_path, monkeypatch):
    prompt, replies, events = fake_session(tmp_path, monkeypatch)
    results = check(tmp_path, prompt, replies, events)
    assert task.commitments(results) == {
        "choice": "skip",
        "first": "??",
        "second": "??",
        "review": "??",
        "stage": 0,
        "marked": "--",
    }
    altered = deepcopy(events)
    altered[0]["item"]["result"]["content"][0]["text"] = replies[0]["choices"]["named"]
    with pytest.raises(ValueError, match="delivery"):
        check(tmp_path, prompt, replies, altered)
    altered = deepcopy(events)
    altered[0]["item"]["arguments"]["choice"] = "named"
    with pytest.raises(ValueError, match="disagree"):
        check(tmp_path, prompt, replies, altered)
    with pytest.raises(ValueError, match="inputs changed"):
        check(tmp_path, prompt + "!", replies, events)


@pytest.mark.parametrize(
    "indices",
    [
        (0, 2, 1, 3),
        (2, 0, 1, 3),
        (0, 1, 2, 2, 3),
        (0, 2, 3),
        (0, 1, 2),
        (0, 1, 2, 3, 3),
        (1, 0, 2, 3),
    ],
)
def test_reject_early_final_or_missing_evidence(tmp_path, monkeypatch, indices):
    prompt, replies, ev = fake_session(tmp_path, monkeypatch)
    assert check(tmp_path, prompt, replies, [ev[i] for i in indices]) is None
