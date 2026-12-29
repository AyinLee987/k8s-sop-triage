from copy import deepcopy

import pytest
from test_crossed_rpc_replay import case

from scripts import crossed_rpc_sessions as s


@pytest.fixture(scope="module")
def all_rows():
    return [case(i) for i in s.TASKS]


def test_locked_same_cards_but_different_sessions(all_rows):
    order = s.schedules(7801)
    assert order == s.schedules(7801)
    left, right, final = [order[phase] for phase in s.ROUNDS]
    assert left != right != final and sorted(left) == sorted(right) == sorted(final)
    assert len({tuple(job[:2]) for job in final}) == 30
    assert len({seed for _, _, seed in final}) == 10
    job = left[0]
    a, b, c = [s.packet(all_rows, job, phase) for phase in s.ROUNDS]
    assert a == b and a[2] == s.h.EDITOR and c[2] == s.h.EXECUTOR
    assert a[1] != c[1] and a[0] != c[0]
    assert a[0].split(s.cards.REVIEW)[1] == c[0].split(s.cards.TASK)[1]


def test_do_not_diagnose_when_control_is_missing(all_rows):
    assert s.release(all_rows)["release"]
    rows = deepcopy(all_rows)
    rows[0]["health"]["X"]["Readiness"] = [0] * 3
    with pytest.raises(ValueError):
        s.release(rows)
    with pytest.raises(ValueError):
        s.packet(rows, [1, "边界", 34], "read2")


@pytest.mark.parametrize("review", [False, True])
def test_strict_schema(review):
    schema = s.cards.fields(review)
    d = {
        k: False if v["type"] == "boolean" else v.get("enum", ["text"])[0]
        for k, v in schema["properties"].items()
    }
    s.check_result(schema, d)
    with pytest.raises(ValueError):
        s.check_result(schema, {**d, "hidden": 32})
    for k in d:
        with pytest.raises(ValueError):
            s.check_result(schema, {**d, k: None})
    with pytest.raises(ValueError):
        s.check_result(schema, {**d, "受影响侧": "网络"})


def test_missing_receipt_is_not_an_empty_review(tmp_path, all_rows):
    with pytest.raises(FileNotFoundError):
        s.lock_readers(tmp_path, all_rows, 1)


def test_decoder_rechecks_private_input_and_answer(tmp_path, all_rows):
    msg, schema, model = s.packet(all_rows, [1, "B", 93], "read1")
    d = {
        k: False if v["type"] == "boolean" else v.get("enum", ["text"])[0]
        for k, v in schema["properties"].items()
    }
    identity = s.h.digest([model, msg, schema, None])
    data = {"model": model, "prompt": msg, "input_hash": identity}
    s.h.put(tmp_path / "input.json", data)
    s.h.put(tmp_path / "schema.json", schema)
    out = tmp_path / "events.jsonl"

    def save():
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": s.h.encode(d)},
            },
            {"type": "turn.completed", "usage": {"input_tokens": 17}},
        ]
        out.write_text("\n".join(s.h.encode(e) for e in events), encoding="utf-8")

    save()
    session = s.h.decode(out.read_bytes(), tmp_path, False)
    session.update(model=model, effort="high", input_hash=identity)
    s.h.put(tmp_path / "session.json", session)
    assert s.verify(tmp_path, msg, schema, model) == session
    with pytest.raises(ValueError):
        s.verify(tmp_path, msg + "!", schema, model)
    d["依据"] = "changed"
    save()
    with pytest.raises(ValueError):
        s.verify(tmp_path, msg, schema, model)
