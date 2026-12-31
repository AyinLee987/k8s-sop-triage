from collections import Counter
from copy import deepcopy

import pytest

from scripts import enum_sessions as e


def test_enum_is_the_only_schema_difference_and_inputs_equal():
    pages = e.s.inputs()
    texts = {(k, "extra"): k for k in pages}
    left, right = e.stages(pages, texts).values()
    assert left.seal()["model"] == right.seal()["model"] == "gpt-6.2-sol"
    starts = []
    for r, task in enumerate((left, right), 1):
        items = list(task.jobs)
        assert len(items) == 180
        before = {}
        for x, y in zip(items[::2], items[1::2], strict=True):
            k, b = task.jobs[x]
            j, c = task.jobs[y]
            assert k == j and {b, c} == {"A" + str(r), "B" + str(r)}
            assert task.prompts[x] == task.prompts[y] == j
            before[k] = b[:1]
        assert Counter(before.values()) == {"A": 45, "B": 45}
        starts.append(before)
        shapes = deepcopy(task.schemas)
        a = shapes["A" + str(r)]
        b = shapes["B" + str(r)]
        assert e.h.digest(a) == e.a.verified()["seal"]["shapes"]["S"]
        assert list(a["properties"]) == list(b["properties"])
        assert list(a["required"]) == list(b["required"])
        assert a["properties"]["service"].pop("enum") == pages["q001"]["services"]
        assert e.h.encode(a) == e.h.encode(b)
    assert list(starts[0]) != list(starts[1])
    assert all(starts[0][k] != starts[1][k] for k in pages)


def test_exact_check_both_conditions():
    options = ["blue", "red"]
    a, b = e.formats(options).values()
    args = {"service": "blue", "dispatch": "hold", "evidence": "primary red"}
    assert e.mark(args, a, options) == e.mark(args, b, options)
    assert not e.mark(dict(reversed(args.items())), b, options)["order"]
    for val in [" blue", "blue ", "Blue", "", "other"]:
        x = {**args, "service": val}
        with pytest.raises(ValueError):
            e.mark(x, a, options)
        assert e.mark(x, b, options)["service"] is None
    for val in [None, 1, [], {}]:
        with pytest.raises(ValueError):
            e.mark({**args, "service": val}, b, options)


@pytest.mark.parametrize("keys", [["q", "q"], ["q"]])
def test_no_unpaired_schedule(keys):
    with pytest.raises(ValueError):
        e.allocation(keys)


def test_quota_only_on_transport_failure(tmp_path):
    file = tmp_path / "events.jsonl"
    err = tmp_path / "err.log"
    err.write_text("", encoding="utf8")
    file.write_text(
        '{"type":"item.completed","text":"quota exceeded"}', encoding="utf8"
    )
    assert not e.exhausted(tmp_path)
    file.write_text('{"type":"error","error":"out of credits"}', encoding="utf8")
    assert e.exhausted(tmp_path)
    file.write_text('{"type":"error","message":"unrelated"}', encoding="utf8")
    assert not e.exhausted(tmp_path)
    err.write_text("usage_limit_reached", encoding="utf8")
    assert e.exhausted(tmp_path)
