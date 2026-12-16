"""Bind grading to the exact synthetic bytes read, including older registered answers."""

import json
from hashlib import sha256

import pytest
import test_compare_grades as comparisons
import test_make_grading_packet as packets
from test_feedback_grading_packet import published

from scripts import compare_grades, make_grading_packet
from triage.grading import digest

lab = packets.lab
FIELD = "answer_sha256"
TEXT = "合成答卷"
PAYLOAD = ('{\r\n  "result": "' + TEXT + '"\r\n}\r\n').encode("utf8")
HASH = sha256(PAYLOAD).hexdigest()


@pytest.mark.parametrize("bind", [True, False])
def test_exact_byte_digest_is_private_and_older_indexes_remain_gradeable(lab, bind):
    folder = packets.sample(lab)
    path, index = folder / "Q-r1.json", folder / "runs.jsonl"
    path.write_bytes(PAYLOAD)
    row = json.loads(index.read_bytes())
    if bind:
        row[FIELD] = HASH
        packets.write(index, row)
    assert make_grading_packet._answer(path, row=row, scenario={}) == (TEXT, HASH)
    key, body = packets.build(lab)
    assert key["Q-A"][FIELD] == HASH and key["Q-A"]["index_sha256"] == digest(row)
    assert TEXT in body and HASH not in body


@pytest.mark.parametrize("bad", [None, False, "", "0" * 64, HASH.upper(), HASH + "\n", HASH[:-1], [HASH]])
def test_only_an_exact_lowercase_digest_can_bind_an_answer(tmp_path, bad):
    path = tmp_path / "Q-r1.json"
    path.write_bytes(PAYLOAD)
    with pytest.raises(ValueError):
        make_grading_packet._answer(path, row={FIELD: bad}, scenario={})


@pytest.mark.parametrize("changed", [b'{"result":"swapped-private-text"}', PAYLOAD.replace(b"\r\n", b"\n")])
def test_late_replacement_or_reformatting_rejects_the_entire_packet(lab, capsys, changed):
    packets.sample(lab, "other")
    folder = packets.sample(lab)
    index = folder / "runs.jsonl"
    packets.write(index, json.loads(index.read_bytes()) | {FIELD: HASH})
    (folder / "Q-r1.json").write_bytes(changed)
    packets.rejected(lab, "other,unit")
    output = capsys.readouterr()
    for private in (TEXT, HASH, "swapped-private-text"):
        assert private not in output.out + output.err


@pytest.mark.parametrize("change_text", [True, False])
def test_registered_old_index_cannot_grade_one_read_and_verify_another(lab, monkeypatch, change_text):
    folder = published(lab, hints=False)
    path = folder / "Q-r1.json"
    row = json.loads((folder / "runs.jsonl").read_bytes())
    assert row["dispatch"] and FIELD not in row
    keys = make_grading_packet.scenario_keys()
    original = path.read_bytes()
    data = json.loads(original)
    if change_text:
        data["result"] = data["messages"][-1]["content"] = "temporary substitute"
    replacement = json.dumps(data, indent=2).encode("utf8")
    assert replacement != original
    # Both versions are valid, but only the original is covered by the dispatch receipt.
    path.write_bytes(replacement)
    assert make_grading_packet._answer(path, row=row, scenario=keys["Q"]) == (
        data["result"],
        sha256(replacement).hexdigest(),
    )
    path.write_bytes(original)
    regular = make_grading_packet._regular
    reads = []

    def swap_once(candidate):
        if candidate != path or reads:
            return regular(candidate)
        path.write_bytes(replacement)
        try:
            reads.append(regular(candidate))
            return reads[0]
        finally:
            # The real journal sees the registered bytes even though the first read saw a substitute.
            path.write_bytes(original)

    with monkeypatch.context() as patch:
        patch.setattr(make_grading_packet, "_regular", swap_once)
        with pytest.raises((ValueError, SystemExit)):
            next(make_grading_packet._batch("cart", keys))
    assert reads == [replacement] and path.read_bytes() == original
    [(sid, run)] = make_grading_packet._batch("cart", keys)
    assert sid == "Q" and run[FIELD] == sha256(original).hexdigest()


@pytest.fixture
def usage(tmp_path, monkeypatch):
    monkeypatch.setattr(compare_grades, "REPO", tmp_path)
    key, _, [row] = comparisons.sample(repeats=1, manifest=False)
    return key, row


@pytest.mark.parametrize("bound_index,bound_link", [(True, True), (False, True), (False, False)])
def test_usage_joins_by_index_without_reopening_the_answer(usage, bound_index, bound_link):
    key, row = usage
    if bound_index:
        row[FIELD] = HASH
        key["XX45-B"]["index_sha256"] = digest(row)
    if bound_link:
        key["XX45-B"][FIELD] = HASH
    comparisons.index([row])
    assert not (compare_grades.REPO / row["answer_file"]).exists()
    assert compare_grades.tokens(key) == {"XX45-B": 110}


@pytest.mark.parametrize(
    "row_hash,link_fields",
    [
        (HASH, {}),
        (HASH, {FIELD: "0" * 64}),
        (HASH.upper(), {FIELD: HASH}),
        (None, {}),
        (None, {FIELD: None}),
        ("bad", {FIELD: "bad"}),
    ],
)
def test_matching_index_digest_cannot_hide_a_different_or_missing_answer_binding(usage, row_hash, link_fields):
    key, row = usage
    row[FIELD] = row_hash
    key["XX45-B"].update(link_fields, index_sha256=digest(row))
    comparisons.index([row])
    with pytest.raises(ValueError):
        compare_grades.tokens(key)
