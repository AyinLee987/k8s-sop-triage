"""Offline CLI protocol tests, using small in-memory stand-ins for authoring and grading."""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

from scripts import basket_trial as trial

READER = "reader-1"
SECRET = "private-key-only"


def test_synthetic_capture_through_real_author_reviewer_and_scorer(tmp_path):
    from test_basket_capture import capture

    source = tmp_path / "synthetic.json"
    root, out = tmp_path / "suite", tmp_path / "review"
    trial._write(source, capture())
    trial.prepare(source, root, seed=19)
    arena = root / "arena"
    brief = trial.begin(arena, READER)
    seen = trial.ask(arena, READER, ["http"])
    assert seen.keys() == brief["tasks"].keys()
    answers = {ticket: [None] * 4 for ticket in seen}
    summary = trial.score(root, READER, answers, out)
    assert summary["tickets"] == len(seen) == 16
    assert summary["totals"]["original"]["queries"] == len(seen)
    assert summary["totals"]["recovery"]["accepted"] == len(seen)
    assert trial._read(out / "measures.json").keys() == seen.keys()
    for ticket, record in trial._read(out / "review.json")["records"].items():
        assert record["original"]["rows"] == [{"op": "http", "reply": seen[ticket]}]


def panel(n):
    tasks, pages, key = {}, {}, {}
    for i in range(1, n + 1):
        name = f"T{i:02d}"
        ops = ["http", "before", "order"] if i % 2 else ["http", "write", "charge"]
        tasks[name] = {"client": [["POST", "/cart", 500]], "sources": ops}
        pages[name] = {op: {"value": f"{name}-{op}"} for op in ops}
        key[name] = SECRET
    return tasks, pages, key


@pytest.fixture
def author(monkeypatch, tmp_path):
    def compose(capture, seed):
        assert type(seed) is int
        return panel(capture["count"])

    monkeypatch.setitem(
        sys.modules,
        "experiments.business.basket_cases",
        SimpleNamespace(PROMPT="提示", compose=compose),
    )
    capture = tmp_path / "capture.json"
    trial._write(capture, {"count": 2})
    return capture


@pytest.fixture
def arena(tmp_path, author):
    root = tmp_path / "trial"
    trial.prepare(author, root, seed=0)
    trial.begin(root / "arena", READER)
    return root / "arena"


def test_cli_round_trip_and_key_read_only_after_review(
    tmp_path, author, monkeypatch, capsys
):
    root, out = tmp_path / "set", tmp_path / "score"
    arena = root / "arena"
    trial.main(["prepare", "--capture", str(author), "--out", str(root), "--seed", "0"])
    assert capsys.readouterr().out == ""
    assert trial._read(root / "local" / "key.json")["seed"] == 0
    monkeypatch.setitem(sys.modules, "experiments.business.basket_cases", None)
    run = ["--arena", str(arena), "--reader", READER]
    tasks, pages, key = panel(2)
    trial.main(["begin", *run])
    assert json.loads(capsys.readouterr().out) == {
        "prompt": "提示",
        "tasks": tasks,
        "limit": 3,
    }
    trial.main(["ask", *run, "http"])
    assert json.loads(capsys.readouterr().out) == {t: pages[t]["http"] for t in tasks}
    trial.main(["ask", *run, "T01=before", "T02=write"])
    assert json.loads(capsys.readouterr().out) == {
        "T01": pages["T01"]["before"],
        "T02": pages["T02"]["write"],
    }
    assert all(
        SECRET not in p.read_text(encoding="utf-8") for p in arena.rglob("*.json")
    )

    actions = []
    submitted = {t: [None] * 4 for t in tasks}
    answers = tmp_path / "answers.json"
    trial._write(answers, submitted)
    original = trial._read

    def read(path):
        if path.name == "key.json":
            actions.append("key")
        return original(path)

    def compare(assigned, data, history, replies):
        actions.append("review")
        assert (assigned, data, replies) == (tasks, pages, submitted)
        assert history == {
            t: [{"op": op, "reply": pages[t][op]} for op in tasks[t]["sources"][:2]]
            for t in tasks
        }
        return {"history": history}

    def summarize(records, private):
        actions.append("score")
        assert set(records) == {"history"} and private == key
        return {"count": 2}, {"detail": 1}

    monkeypatch.setattr(trial, "_read", read)
    monkeypatch.setitem(
        sys.modules, "triage.basket_review", SimpleNamespace(compare=compare)
    )
    monkeypatch.setitem(
        sys.modules,
        "experiments.business.basket_score",
        SimpleNamespace(summarize=summarize),
    )
    trial.main(
        [
            "score",
            "--root",
            str(root),
            "--reader",
            READER,
            "--answers",
            str(answers),
            "--out",
            str(out),
        ]
    )
    assert actions == ["review", "key", "score"]
    assert (
        json.loads(capsys.readouterr().out)
        == trial._read(out / "summary.json")
        == {"count": 2}
    )
    assert trial._read(out / "measures.json") == {"detail": 1}
    review = trial._read(out / "review.json")
    assert review["reader"] == READER and set(review["records"]["history"]) == set(
        tasks
    )
    with pytest.raises(FileExistsError):
        trial.score(root, READER, submitted, out)
    assert trial._read(out / "review.json") == review


def test_public_copy_works_without_private_key_and_readers_are_independent(
    arena, tmp_path
):
    (arena.parent / "local").rename(tmp_path / "hidden")
    trial.begin(arena, "reader-2")
    for _ in range(3):
        assert list(trial.ask(arena, READER, ["T01=http"])) == ["T01"]
    with pytest.raises(ValueError, match="budget"):
        trial.ask(arena, READER, ["T02=write", "T01=before"])
    assert len(trial.ask(arena, "reader-2", ["http"])) == 2
    *_, history, count = trial._resume(arena, READER)
    assert count == 3 and not history["T02"]


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["charge"],
        ["http", "write"],
        ["T02=order"],
        ["T01=write"],
        ["T01=http", "T02=unknown"],
        ["T01=http", "T03=http"],
        ["T01=http", "T01=order"],
        ["T01=HTTP"],
        ["T00=order"],
        ["T01=before=order"],
        ["T01=../local/key.json"],
    ],
)
def test_invalid_request_never_spends_a_partial_step(arena, args):
    with pytest.raises(ValueError):
        trial.ask(arena, READER, args)
    assert trial._resume(arena, READER)[-1] == 0


@pytest.mark.parametrize(
    "damage",
    [
        "duplicate",
        "forged",
        "rename",
        "swap",
        "reader",
        "extra",
        "pages",
        "brief",
        "type",
    ],
)
def test_replay_refuses_edited_queries_and_changed_inputs(arena, damage):
    room = arena / READER
    trial.ask(arena, READER, ["http"])
    trial.ask(arena, READER, ["T01=before"])
    first = room / "step-001.json"
    saved = trial._read(first)
    if damage == "duplicate":
        first.write_text('{"results": {}, "results": {}}', encoding="utf-8")
    elif damage == "rename":
        first.rename(room / "step-003.json")
    elif damage == "swap":
        second = room / "step-002.json"
        first.write_bytes(second.read_bytes())
        second.write_bytes(trial._bytes(saved))
    elif damage == "extra":
        trial._write(room / "other.json", {})
    elif damage in ("pages", "brief"):
        file = arena / f"{damage}.json"
        data = trial._read(file)
        if damage == "brief":
            data["prompt"] = "changed"
        else:
            data["T01"]["http"] = None
        file.write_bytes(trial._bytes(data))
    else:
        if damage == "reader":
            saved["reader"] = "reader-2"
        elif damage == "type":
            saved["step"] = True
        else:
            # Recomputing the first step alone cannot change its successor's binding.
            saved["results"]["T01"] = {
                "op": "before",
                "reply": panel(2)[1]["T01"]["before"],
            }
            del saved["digest"]
            saved["digest"] = trial._digest(saved)
        first.write_bytes(trial._bytes(saved))
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["http"])


def test_numeric_order_beyond_99_separate_steps(tmp_path, author):
    capture = tmp_path / "large.json"
    trial._write(capture, {"count": 99})
    root = tmp_path / "large"
    trial.prepare(capture, root)
    arena = root / "arena"
    tasks = trial.begin(arena, READER)["tasks"]
    for t in tasks:
        trial.ask(arena, READER, [t + "=http"])
    trial.ask(arena, READER, ["T01=order"])
    trial.ask(arena, READER, ["T01=before"])
    *_, history, count = trial._resume(arena, READER)
    assert count == 101
    assert [entry["op"] for entry in history["T01"]] == ["http", "order", "before"]
    assert len(history["T99"]) == 1


def test_no_overwrite_or_reader_path_escape(arena, author):
    with pytest.raises(FileExistsError):
        trial.prepare(author, arena.parent)
    with pytest.raises(FileExistsError):
        trial.begin(arena, READER)
    for invalid in ("../local", "reader-1/../../local", "reader-2\n"):
        with pytest.raises(ValueError):
            trial.begin(arena, invalid)


def test_abort_before_key_on_incomplete_or_rejected_answers(
    arena, monkeypatch, tmp_path
):
    (arena.parent / "local").rename(tmp_path / "hidden")
    out = tmp_path / "absent"

    def reject(*_):
        raise ValueError("review rejected")

    monkeypatch.setitem(
        sys.modules, "triage.basket_review", SimpleNamespace(compare=reject)
    )
    with pytest.raises(ValueError, match="per ticket"):
        trial.score(arena.parent, READER, {}, out)
    with pytest.raises(ValueError, match="review rejected"):
        trial.score(arena.parent, READER, dict.fromkeys(panel(2)[0]), out)
    assert not out.exists()


def test_missing_last_step_blocks_queries_and_scoring_even_with_an_intact_prefix(
    arena, tmp_path
):
    for _ in range(3):
        trial.ask(arena, READER, ["T01=http"])
    room = arena / READER
    (room / "step-003.json").unlink()
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["T01=order"])
    with pytest.raises(ValueError):
        trial.score(arena.parent, READER, {}, tmp_path / "forbidden")
    assert not (room / "step-003.json").exists()
    assert not (tmp_path / "forbidden").exists()
    assert len(list((arena / trial.EXECUTOR / READER).glob("head-*.json"))) == 4


def test_rewriting_tail_and_recomputing_public_hash_is_not_a_valid_history(arena):
    trial.ask(arena, READER, ["T01=http"])
    path = arena / READER / "step-001.json"
    entry = trial._read(path)
    del entry["digest"]
    entry["results"] = {"T02": {"op": "write", "reply": panel(2)[1]["T02"]["write"]}}
    entry["digest"] = trial._digest(entry)
    path.write_bytes(trial._bytes(entry))
    with pytest.raises(ValueError, match="executor"):
        trial.ask(arena, READER, ["http"])


@pytest.mark.parametrize(
    "damage", ["step", "receipt", "missing", "bad-number", "extra"]
)
def test_incomplete_or_invalid_last_receipt_cannot_be_repaired_by_replay(arena, damage):
    trial.ask(arena, READER, ["T01=http"])
    head = arena / trial.EXECUTOR / READER / "head-001.json"
    step = arena / READER / "step-001.json"
    if damage in ("receipt", "step"):
        path = head if damage == "receipt" else step
        path.write_bytes(path.read_bytes()[:-1])
    elif damage == "missing":
        head.unlink()
    elif damage == "extra":
        trial._write(head.with_name("head-003.json"), {})
    else:
        head.write_bytes(trial._bytes({**trial._read(head), "step": True}))
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["T02=write"])
    assert not (step.parent / "step-002.json").exists()


def test_moving_all_public_records_cannot_reset_the_reader(arena, tmp_path):
    trial.ask(arena, READER, ["http"])
    (arena / READER).rename(tmp_path / "public-prefix")
    with pytest.raises(FileExistsError):
        trial.begin(arena, READER)
    assert not (arena / READER).exists()
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["http"])


def test_legacy_or_unanchored_trial_is_not_silently_upgraded(arena, tmp_path):
    trial.ask(arena, READER, ["http"])
    (arena / trial.EXECUTOR).rename(tmp_path / "detached")
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["http"])
    with pytest.raises(ValueError):
        trial.begin(arena, "reader-7")
    assert not (arena / trial.EXECUTOR).exists()
    assert not (arena / "reader-7").exists()


def test_missing_executor_session_is_not_rebuilt_from_intact_public_records(
    arena, tmp_path
):
    trial.ask(arena, READER, ["http"])
    ledger = arena / trial.EXECUTOR / READER
    ledger.rename(tmp_path / "detached")
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["http"])
    with pytest.raises(FileExistsError):
        trial.begin(arena, READER)
    assert not ledger.exists()


@pytest.mark.parametrize("interrupted", ["partial-head", "before-step", "partial-step"])
def test_writer_crash_cannot_reuse_a_reserved_step(arena, monkeypatch, interrupted):
    append = trial._append

    def interrupt(path, value):
        if (path.name == "head-001.json") == (interrupted == "partial-head"):
            if interrupted != "before-step":
                with path.open("xb") as stream:
                    stream.write(trial._bytes(value)[:15])
            raise OSError("interrupted")
        append(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(trial, "_append", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            trial.ask(arena, READER, ["http"])
    prior = {p: p.read_bytes() for p in arena.rglob("*.json")}
    with pytest.raises(ValueError):
        trial.ask(arena, READER, ["T02=charge"])
    assert prior == {p: p.read_bytes() for p in arena.rglob("*.json")}


def test_interruption_after_commit_still_charges_exactly_one_step(arena, monkeypatch):
    append = trial._append

    def interrupt(path, value):
        append(path, value)
        if path.name == "step-001.json":
            raise OSError("reply not delivered")

    with monkeypatch.context() as patch:
        patch.setattr(trial, "_append", interrupt)
        with pytest.raises(OSError, match="reply not delivered"):
            trial.ask(arena, READER, ["T01=http"])
    for _ in range(2):
        *_, history, count = trial._resume(arena, READER)
        assert count == len(history["T01"]) == 1
        assert history["T01"][0]["op"] == "http"
    trial.ask(arena, READER, ["T01=before"])
    trial.ask(arena, READER, ["T01=order"])
    with pytest.raises(ValueError, match="budget"):
        trial.ask(arena, READER, ["http"])


def test_simultaneous_queries_at_the_same_prefix_have_one_winner(arena, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    barrier = Barrier(2)
    append = trial._append

    def race(path, value):
        if path.name == "head-001.json":
            barrier.wait(timeout=5)
        append(path, value)

    def attempt(op):
        try:
            return trial.ask(arena, READER, [f"T01={op}"])
        except FileExistsError:
            return None

    monkeypatch.setattr(trial, "_append", race)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ["http", "order"]))
    assert outcomes.count(None) == 1
    *_, history, count = trial._resume(arena, READER)
    assert count == len(history["T01"]) == 1
    assert {"T01": history["T01"][0]["reply"]} in outcomes
    trial.ask(arena, READER, ["T01=http"])
    trial.ask(arena, READER, ["T01=http"])
    with pytest.raises(ValueError, match="budget"):
        trial.ask(arena, READER, ["T01=http"])


@pytest.mark.parametrize("change", ["key", "seed", "suite", "digest", "recompute"])
def test_key_or_seed_changes_rejected_after_review_before_grading(
    arena, change, tmp_path, monkeypatch
):
    path = arena.parent / "local" / "key.json"
    value = trial._read(path)
    if change == "key":
        value["key"]["T01"] = "different"
    elif change in ("seed", "recompute"):
        value["seed"] += 1
    else:
        value[change] = "bad"
    if change == "recompute":
        del value["digest"]
        value["digest"] = trial._digest(value)
    path.write_bytes(trial._bytes(value))
    order = []
    monkeypatch.setitem(
        sys.modules,
        "triage.basket_review",
        SimpleNamespace(compare=lambda *_: order.append("review")),
    )
    monkeypatch.setitem(
        sys.modules,
        "experiments.business.basket_score",
        SimpleNamespace(summarize=lambda *_: pytest.fail("must not grade")),
    )
    out = tmp_path / "invalid"
    with pytest.raises(ValueError):
        trial.score(arena.parent, READER, dict.fromkeys(panel(2)[0]), out)
    assert order == ["review"] and not out.exists()
