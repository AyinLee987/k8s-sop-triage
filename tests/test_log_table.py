"""Synthetic round trips, including malicious or ambiguous raw lines. No external tokenizer needed."""

import json
import random
from dataclasses import replace

import pytest
from test_trajectory_cost import SECRET, fixture, result

from scripts import log_table_eval as compare
from triage import log_table


def make(i, **fields):
    return {
        "timestamp": f"2026-01-01T00:00:00.{i:03d}Z",
        "message": "request complete",
        "http.req.id": f"{SECRET}-{i}",
        "http.resp.status": 200,
        "http.resp.took_ms": 7,
        **fields,
    }


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def sample():
    return "\n".join(dump(make(i)) for i in range(25))


def test_mixed_groups_and_original_order():
    lines = ["", "|0 []", log_table.INTRO, "heading 你好", "plain\r", "0 [1,2]"]
    for i in range(60):
        obj = make(i)
        if i % 3 == 0:
            obj = {"nested": {"list": [True, None, {}, -0.01, "✨\\n"]}, **obj}
        if i % 3 == 1:
            obj = dict(reversed(list(obj.items())))
        lines.append(json.dumps(obj) if i % 3 == 2 else dump(obj))
    lines.append(lines[-1])
    lines.append("")
    text = "\n".join(lines)
    packed = log_table.pack(text)
    assert packed.grouped == 61
    assert packed.restore().encode() == text.encode()
    assert len(packed.text.encode()) < len(text.encode())
    assert len(json.loads(packed.text.split("\n")[1])) == 3
    assert SECRET not in repr(packed)
    assert packed.text.split("\n")[2:8] == ["|" + s for s in lines[:6]]


@pytest.mark.parametrize(
    "raw",
    [
        '{"duplicate":23,"duplicate":43}',
        '{"k":{"a":0,"a":1}}',
        '{"a":NaN}',
        '{"a":1e999}',
        "[]",
        "42",
        r'{"date":"\u1234"}',
        '   {"a":3}',
        '{"k":1}\r',
        '{"a":',
        '{"a":-0}',
        r'{"a":"\udfff"}',
        '{"message":"\\u003cscript\\u003e"}',
        '{"long key":"a"}',
    ],
)
def test_do_not_guess_noncanonical_records(raw):
    text = sample() + ("\n" + raw) * 3
    packed = log_table.pack(text, protect=False)
    assert packed.grouped == 25
    assert packed.text.endswith(("\n|" + raw) * 3)
    assert packed.restore() == text


@pytest.mark.parametrize("raw", ["", "foo", "no\njson", '{"a":1}\n{"a":2}\n{"a":3}', "x\n" * 600000])
def test_no_gain_or_over_bound(raw):
    page = log_table.pack(raw)
    assert not page.grouped and page.text == page.restore() == raw


def test_protected_details_and_full_context_accounting():
    lines = [dump(make(i, **{"http.resp.took_ms": 180})) for i in range(4)]
    lines.append(dump(make(42, **{"http.resp.status": 501})))
    lines.append(dump(make(42, message="request error", error="deadline exceeded")))
    body = sample() + "\n" + "\n".join(lines)
    footer = "\n" + "\n".join(
        [
            "=" * 80,
            "LOG QUERY METADATA",
            "=" * 80,
            "deadline exceeded",
            "Total logs found before filtering: 500",
            "Display: Showing newest 31",
            "=" * 80,
        ]
    )
    data = body + footer
    msg = "metadata\n" + data
    for mode in (True, False):
        page = log_table.pack(body, protect=mode)
        assert page.restore() == body and page.grouped >= 25
        stats = compare.compare(msg, data, 5, compare._count, mode)
        assert (stats["slow"], stats["pairs"], stats["signals"], stats["paired_lines"]) == (4, 1, 1, 2)
        assert stats["carried_removed"] == stats["removed"] * 5
        assert stats["removed"] == len(body.encode()) - len(page.text.encode())
        assert stats["important_grouped"] == (0 if mode else 5)
        if mode:
            assert all("|" + line in page.text for line in lines)


def test_changed_layout_or_values_are_not_valid_substitutes():
    page = log_table.pack(sample())
    for bad in (
        replace(page, digest="0" * 64),
        replace(page, text=page.text + "\n|extra"),
        replace(page, text=page.text.replace("request complete", "truncated")),
        replace(page, text=page.text.replace("\n0 [", "\n4 [")),
        replace(page, text=page.text.replace("\n0 [", "\n0 [42,")),
        replace(page, text=page.text.replace(log_table.INTRO, "changed")),
    ):
        with pytest.raises(ValueError):
            bad.restore()


def test_even_byte_savings_can_cost_more_tokens():
    msg = "prompt\n" + sample()
    stats = compare.compare(msg, sample(), 8, lambda text: 1000 if text == msg else 1001, True)
    assert stats["reverted"] == 1 and stats["avoided_growth"] == 1 and not stats["removed"]
    with pytest.raises(ValueError, match="suffix"):
        compare.compare(msg, "other", 2, len, True)
    assert not compare.compare(msg, None, 4, len, False)["packed"]


def test_seeded_variety():
    rng = random.Random(48)
    strings = ["🙂", "a\nb", "\x00", "\\", "中文", "1 [false]", '"', "\r", "false", "2026-10-10T01:01:01Z"]
    for _ in range(35):
        rows = [
            dump(make(i, message=rng.choice(strings), code=rng.choice([0, False, True, None, "3", [], {}])))
            for i in range(38)
        ]
        rng.shuffle(rows)
        text = "\n".join(rows)
        assert log_table.pack(text).restore() == text


def test_only_numeric_counts_leave_the_local_reader(tmp_path):
    row = fixture([result(sample()), result(sample(), partial=True)], [result("no data", status="no_data")])
    src = tmp_path / "FL02-r1.json"
    src.write_text(json.dumps(row))
    data = compare.evaluate(src)
    assert data["unit"] == "bytes"
    assert compare.report(json.loads(json.dumps(data))) == compare.report(data)
    assert SECRET not in json.dumps(data) + compare.report(data)
    for mode in compare.MODES:
        summary = data["totals"][mode]
        assert summary["calls"] == 3 and summary["verified"] == summary["packed"] == 1
        assert summary["carried_removed"] == summary["removed"] * 2
    with pytest.raises(ValueError, match="unexpected tokenizer"):
        compare.local_tokenizer(src)
    src.write_bytes(b"0" * 6367146)
    with pytest.raises(ValueError, match="hash"):
        compare.local_tokenizer(src)
