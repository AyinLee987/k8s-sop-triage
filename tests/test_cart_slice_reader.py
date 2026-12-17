"""Verify the experimental contrast, page identities and uncertainty counts."""

import json
from copy import deepcopy
from hashlib import sha256

import pytest
from test_cart_decision_dispatch import logs as logs  # noqa: PLC0414 - shared fixture
from test_cart_slice_dispatch import Memory
from test_cart_slice_dispatch import api as api  # noqa: PLC0414 - shared fixture

from scripts import cart_slice_reader as task
from scripts import cart_slice_reader_score as score


def test_one_arm_per_sheet_and_exactly_one_visible_change(api, logs):
    sheets = task.collect(api, logs, None, None, Memory)
    pages = {}
    for label, pairs in task.assignments().items():
        assert sorted(i for i, _ in pairs) == list(range(15))
        assert sum(edit for _, edit in pairs) == (8 if label == "A" else 7)
        lines = task.render(sheets[label]).decode().splitlines()[-15:]
        for pos, (line, pair) in enumerate(zip(lines, pairs, strict=True), 1):
            prefix, payload = line.split(" ", 1)
            assert prefix == str(pos)
            page = json.loads(payload)
            assert set(page) == {"frontend", "services", "endpointslices"}
            assert pair not in pages
            pages[pair] = page
            target, mode, row, _ = score._key(*pair)
            (service,) = page["services"]
            rows = page["endpointslices"]
            if isinstance(rows[0], list):
                (rows,) = rows
            assert service["name"] == rows[row - 1]["svc"] == target
            assert len(page["frontend"]) == 2 and len(rows) == 3
            if service["selector"] != {"app": target}:
                assert mode == "S"
            elif service["ports"][0]["targetPort"] != service["ports"][0]["port"]:
                assert mode == "T"
            elif rows[row - 1]["members"][0]["ready"] is not True:
                assert mode == "R"
            elif "slicePorts" not in rows[row - 1]:
                assert mode == "U"
            else:
                assert mode == (
                    "M" if rows[row - 1]["slicePorts"][0]["port"] == service["ports"][0]["port"] else "P"
                )
    for i in range(15):
        assert task._original(pages[i, True], score._key(i, True)[0]) == pages[i, False]


@pytest.fixture
def sample(tmp_path, monkeypatch):
    answers, hashes = {}, {}
    for key, pairs in task.assignments().items():
        raw = key.encode()
        (tmp_path / (key + ".txt")).write_bytes(raw)
        hashes[key] = sha256(raw).hexdigest()
        answers[key] = {str(i): score._key(*pair) for i, pair in enumerate(pairs, 1)}
    monkeypatch.setattr(score, "_SHEETS", hashes)
    return [answers, deepcopy(answers)]


def test_separate_service_evidence_from_method_claims(tmp_path, sample):
    sample[1]["A"]["3"][1] = "M"  # Lucky guess for a true match, without visible ports.
    sample[1]["A"]["1"][2] = 1
    sample[1]["B"]["1"][3] = "N"
    sample[1]["A"]["4"][3] = "Y"
    summary = score.measure(tmp_path, sample)
    assert summary["agreements"] == 26
    first, second = summary["rounds"]
    for name, n in (("original", 6), ("target", 12)):
        assert first[name]["resolved"] == n and first[name]["exact"] == first[name]["pages"] == 15
        assert first[name]["uncertain_ready"] == 3 and first[name]["uncertain_port"] == 12 - n
    assert second["original"]["unsupported_decision"] == 2
    assert second["original"]["resolved"] == 5 and second["original"]["citation"] == 14
    assert second["target"]["unsupported_method"] == 2
    assert second["target"]["exact"] == 13 and second["target"]["resolved"] == 12
    assert "shippingservice" not in json.dumps(summary)


@pytest.mark.parametrize("bad", (True, 1.0, 0, "1", 4, None))
def test_strict_indices(tmp_path, sample, bad):
    sample[0]["B"]["2"][2] = bad
    with pytest.raises(ValueError):
        score.measure(tmp_path, sample)


@pytest.mark.parametrize(
    "part", ("sheet", "round", "page", "order", "blank", "state", "length", "method", "name")
)
def test_damage_is_not_abstention(tmp_path, sample, part):
    page = sample[1]["A"]["2"]
    if part == "sheet":
        del sample[1]["B"]
    if part == "round":
        sample.pop()
    if part == "page":
        del sample[1]["A"]["2"]
    if part == "order":
        (tmp_path / "A.txt").write_bytes(b"B")
    if part == "blank":
        sample[0] = {}
    if part == "state":
        page[1] = "?"
    if part == "length":
        page.append(None)
    if part == "method":
        page[-1] = None
    if part == "name":
        page[0] = "frontend"
    with pytest.raises(ValueError):
        score.measure(tmp_path, sample)


def test_cli_new_file_and_no_answer_echo(tmp_path, sample, capsys):
    data = tmp_path / "answers"
    out = tmp_path / "score"
    args = ["--answers", str(data), "--sheets", str(tmp_path), "--out", str(out)]
    data.write_bytes(b'{"hidden":0,"hidden":1}')
    with pytest.raises(SystemExit):
        score.main(args)
    assert not out.exists() and "hidden" not in capsys.readouterr().err
    data.write_bytes(json.dumps(sample).encode())
    score.main(args)
    first = out.read_bytes()
    assert json.loads(first)["agreements"] == 30
    with pytest.raises(SystemExit):
        score.main(args)
    assert out.read_bytes() == first


def test_publisher_writes_only_sheets_in_new_directory(tmp_path, monkeypatch, capsys):
    target = tmp_path / "trial"
    args = ["--source", "a", "--logs-source", "b", "--jq", "c", "--out", str(target)]
    monkeypatch.setattr(task, "reproduce", lambda *_: {k: [{"test": k}] * 15 for k in "AB"})
    task.main(args)
    assert json.loads(capsys.readouterr().out) == {
        f.stem: sha256(f.read_bytes()).hexdigest() for f in target.iterdir()
    }
    with pytest.raises(SystemExit):
        task.main(args)
