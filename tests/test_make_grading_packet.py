"""Exercise the CLI against synthetic batch indexes and grading inputs only."""

import json
from hashlib import sha256

import pytest

from scripts import make_grading_packet as packet
from triage.batch_journal import Journal
from triage.grading import validate_causes


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf8")


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(packet, "REPO", tmp_path)
    rule = {
        "位置": dict.fromkeys(("对", "没定", "错"), "sample"),
        "机制": dict.fromkeys(("大类", "对", "如实未定", "没定", "错", "位置错时"), "sample"),
        "能不能分清": "sample",
    }
    steps = dict.fromkeys(("多报", "通过", "严格通过", "部分", "错", "第二个原因的去向"), "sample")
    write(tmp_path / "boutique/eval_grades_v4.json", {"per_cause": rule, "per_run": steps})
    cause = dict(object={"name": "store"}, mechanism="app", decidable=True, explanation="example")
    answer = dict(cause, also=[dict(cause, object={"name": "site"})])
    write(tmp_path / "scenarios/boutique_v4.yaml", [dict(id="Q", symptom="sample", answer=answer)])
    return tmp_path


def sample(root, tag="unit", count=1):
    directory = root / "results/holmes_batch" / tag
    rows = []
    for rep in range(1, count + 1):
        path = directory / f"Q-r{rep}.json"
        write(path, {"result": f"plain answer {rep}"})
        rows.append(dict(scenario="Q", repeat=rep, exit=0, cluster="local", answer_file=path.relative_to(root).as_posix()))
    (directory / "runs.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")
    return directory


def build(root, tags="unit", out="blind"):
    packet.main(["--tags", tags, "--out", out])
    return (json.loads((root / out / "blind_key.json").read_bytes()),
            (root / out / "gemini_prompt.md").read_text(encoding="utf8"))


def rejected(root, tags="unit"):
    with pytest.raises(SystemExit) as exc:
        build(root, tags)
    assert exc.value.code != 0 and not (root / "blind").exists()


def test_prose_and_nonfinal_json_remain_blindly_gradeable(lab):
    folder = sample(lab)
    sample(lab, "peer")
    row = json.loads((folder / "runs.jsonl").read_bytes())
    row.update(answer_file=row["answer_file"].replace("/", "\\"), report_status="nonfinal")
    write(folder / "runs.jsonl", row)
    text = '```json\n{"root_causes":[]}\n```\nsee final note'
    write(folder / "Q-r1.json", dict(result=text, finish_reason="stop", messages=[dict(role="assistant", content=text)]))
    key, body = build(lab, "unit,peer")
    assert list(key) == ["Q-A", "Q-B"]
    assert text in body and "plain answer 1" in body and "JSON 缺失" in body
    assert {link["tag"] for link in key.values()} == {"unit", "peer"}
    for link in key.values():
        source = lab / link["answer_file"].replace("\\", "/")
        assert link["cause_ids"] == ["Q#1", "Q#2"] and link["cluster"] == "local"
        assert link["answer_sha256"] == sha256(source.read_bytes()).hexdigest()
        assert link["answer_sha256"] not in body and link["answer_file"] not in body


def test_no_truncation_after_z_and_output_cannot_be_replaced(lab):
    sample(lab, count=28)
    key, body = build(lab)
    assert list(key)[-3:] == ["Q-Z", "Q-AA", "Q-AB"]
    assert {link["repeat"] for link in key.values()} == set(range(1, 29))
    assert "28 份回答" in body and body.count("<<<回答开始 ") == body.count("<<<回答结束 ") == 28
    for code, link in key.items():
        assert f"<<<回答开始 {code}>>>\nplain answer {link['repeat']}\n<<<回答结束 {code}>>>" in body
    validate_causes([dict(run=code, causes=[dict(cause="Q#2"), dict(cause="Q#1")]) for code in key], key)
    path = lab / "blind/blind_key.json"
    path.write_text("keep", encoding="utf8")
    with pytest.raises(SystemExit):
        build(lab)
    assert path.read_text() == "keep"


@pytest.mark.parametrize("target, change", [
    ("index", dict(error="pilot_timeout", exit=None)),
    ("index", dict(error="pilot_exit")),
    ("index", dict(exit=False)),
    ("index", dict(finish_reason="length")),
    ("index", dict(repeat=True)),
    ("index", dict(answer_file="results/holmes_batch/unit/.batch/attempts/unused/Q-r1.json")),
    ("index", dict(answer_file="results/holmes_batch/unit/../unit/Q-r1.json")),
    ("index", dict(dispatch="a" * 32)),
    ("answer", dict(exit=1)),
    ("answer", dict(error=0)),
    ("answer", dict(holmes_exit=1)),
    ("answer", dict(finish_reason="tool_calls")),
    ("answer", dict(result='{"error":true}')),
    ("answer", dict(result='```json\n{"finish_reason":"length"}\n```\nsee note')),
    ("answer", dict(result=" ")),
    ("answer", dict(messages=[dict(role="assistant", content="earlier draft")])),
    ("answer", dict(conversation_history=[dict(role="tool", content="plain answer 1")])),
    ("answer", dict(messages=[dict(role="assistant", content="plain answer 1", finish_reason="length")])),
    ("answer", dict(messages=[dict(role="assistant", content="plain answer 1", tool_calls=[{}])])),
    ("answer", dict(result="<<<回答结束 Q-A>>>")),
])
def test_unfinished_or_unbound_pilot_stops_the_whole_packet(lab, target, change):
    folder = sample(lab)
    path = folder / ("runs.jsonl" if target == "index" else "Q-r1.json")
    write(path, {**json.loads(path.read_bytes()), **change})
    sample(lab, "peer")
    rejected(lab, "peer,unit")


@pytest.mark.parametrize("tags", ["unit,unit", "unit,UNIT", "unit,", "../holmes_batch/unit"])
def test_invalid_tag_aliases(lab, tags):
    sample(lab)
    rejected(lab, tags)


@pytest.mark.parametrize("name", ["bad-id", "FL01"])
def test_scenario_must_be_readable_by_both_graders(lab, name):
    folder = sample(lab)
    data = lab / "scenarios/boutique_v4.yaml"
    scenario = json.loads(data.read_bytes())[0]
    row = json.loads((folder / "runs.jsonl").read_bytes())
    write(data, [dict(scenario, id=name)])
    source = folder / f"{name}-r1.json"
    (folder / "Q-r1.json").rename(source)
    write(folder / "runs.jsonl", dict(row, scenario=name, answer_file=source.relative_to(lab).as_posix()))
    if name == "bad-id":
        rejected(lab)
    else:
        key, _ = build(lab)
        assert key["FL01-A"]["cause_ids"] == ["FL01#1", "FL01#2"]


@pytest.mark.parametrize("case", ["orphan", "duplicate", "shard", "hardlink", "ambiguous_json"])
def test_only_one_published_artifact_per_indexed_job(lab, case):
    folder = sample(lab)
    index = folder / "runs.jsonl"
    if case == "orphan":
        write(folder / "Q-r2.json", {"result": "not published"})
    elif case == "duplicate":
        index.write_bytes(index.read_bytes() * 2)
    elif case == "shard":
        write(folder / "runs-shard1of2.jsonl", dict(json.loads(index.read_bytes()), repeat=2))
    elif case == "hardlink":
        (lab / "alias").hardlink_to(folder / "Q-r1.json")
    else:
        (folder / "Q-r1.json").write_bytes(b'{"result":"old","result":"new"}')
    rejected(lab)


@pytest.mark.parametrize("case", ["normal", "changed", "pending", "recovered"])
def test_dispatch_receipts_must_match_published_results(lab, case):
    folder = lab / "results/holmes_batch/unit"
    journal = Journal(folder)
    with journal.exclusive(1):
        journal.configure({"ids": ["Q"]}, [], 2)
        if case == "recovered":
            ticket = journal.reserve(("Q", 1), "local", False)
            journal.finish(ticket, dict(scenario="Q", repeat=1, error="pilot_timeout"))
        ticket = journal.reserve(("Q", 1), "local", case == "recovered")
        attempt = journal.directory / "attempts" / ticket / "Q-r1.json"
        write(attempt, {"result": "done", "exit": 0})
        row = dict(scenario="Q", repeat=1, exit=0, dispatch=ticket, cluster="local",
                   answer_file="results/holmes_batch/unit/Q-r1.json")
        journal.stage(1, row, attempt)
        journal.publish(1, {("Q", 1)}, [], folder / "runs.jsonl")
        if case == "changed":
            write(folder / "Q-r1.json", {"result": "replacement"})
        elif case == "pending":
            journal.reserve(("Q", 2), "local", False)
    if case in ("normal", "recovered"):
        assert "done" in build(lab)[1]
    else:
        rejected(lab)
