"""Synthetic binding checks. No private reports or prior model results."""

import json

import pytest

from scripts import exclusion_names
from scripts import exclusion_names_audit as audit

FENCE = chr(96) * 3
ITEM = r'{"object":"cart\u0073ervice","why":"嵌套 ], {\"quoted\"}\n，🧭日志 CPU"}'
ANSWER = (
    '{"decoy":{"not_causes":[' + ITEM + "]},\r\n"
    '"root_causes":[],"not_\\u0063auses" : [ \n'
    + ITEM
    + " ,\r\n  "
    + ITEM
    + '\n ], "end":true}'
)


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        ("", ""),
        ("\n　 \t", " \t"),
        ("  文字🧭\r\n" + FENCE + "JSON\r\n \t", "\r\n" + FENCE + "\n　"),
        ("\n" + FENCE + "json ", FENCE + "  "),
        (
            "\t\n"
            + FENCE
            + "json\n"
            + ANSWER
            + "\n"
            + FENCE
            + "\n\n"
            + FENCE
            + "json\n",
            "\n" + FENCE,
        ),
    ],
)
def test_repeated_escaped_objects_original_character_offsets(prefix, suffix):
    text = prefix + ANSWER + suffix
    report = audit.project(text)
    first = text.rindex(ITEM + " ,")
    last = text.rindex(ITEM)
    assert report["status"] == "complete"
    expected = exclusion_names.inspect(text)
    assert len(report["rows"]) == 2
    for row, base, pos in zip(
        report["rows"], expected["rows"], [first, last], strict=True
    ):
        assert row == {**base, "span": [pos, pos + len(ITEM)]}
        a, b = row["span"]
        assert text[a:b] == ITEM
        assert json.loads(text[a:b])["object"] == row["C"][0] == "cartservice"


@pytest.mark.parametrize(
    "text",
    [
        "",
        "说明",
        '{"root_causes":[]}',
        '{"root_causes":[],"not_causes":[]}',
        FENCE + "json\n" + ANSWER + "\n" + FENCE + "\nafter",
        ANSWER.replace('"end":true', '"not_causes":[]'),
        ANSWER[:-1],
    ],
)
def test_preserve_missing_and_invalid_status(text):
    got = audit.project(text)
    assert got == exclusion_names.inspect(text)
    assert not got["rows"]
    assert all(
        part == {"rows": [], "overlap": []}
        for part in audit.match(got, "frontend", []).values()
    )


def sample():
    return audit.project(
        json.dumps(
            {
                "root_causes": [{"object": "frontend"}],
                "not_causes": [
                    {"object": "frontend,cartservice,redis-cart"},
                    {"object": "cartservice"},
                    {"object": "未命名"},
                    {"object": "frontend"},
                ],
            }
        )
    )


def test_summary_counts_reports_entries_mentions_and_unique_services_per_report():
    data = {
        "first": sample(),
        "second": audit.project(ANSWER),
        "third": audit.project("plain"),
    }
    result = audit.summary(data)
    assert result == {
        "n": 3,
        "status": {"complete": 2, "unstructured": 1},
        "entries": 6,
        "unnamed": 1,
        "arms": {
            "A": {"reports": 2, "rows": 5, "mentions": 7, "pairs": 4},
            "B": {"reports": 2, "rows": 4, "mentions": 5, "pairs": 3},
            "C": {"reports": 2, "rows": 3, "mentions": 4, "pairs": 3},
        },
    }
    assert audit.summary({})["arms"]["B"] == dict.fromkeys(
        ("reports", "rows", "mentions", "pairs"), 0
    )
    assert json.loads(json.dumps(result)) == result


def test_half_open_intersection_by_service_and_arm():
    report = sample()
    a, b, c, d = [r["span"] for r in report["rows"]]
    spans = [[0, a[0]], [a[1], b[0]], [b[1] - 1, b[1] + 3], c, d, d]
    assert audit.match(report, "cartservice", iter(spans)) == {
        "A": {"rows": [1, 2], "overlap": [2]},
        "B": {"rows": [1, 2], "overlap": [2]},
        "C": {"rows": [1], "overlap": []},
    }
    assert audit.match(report, "frontend", spans) == {
        "A": {"rows": [1, 4], "overlap": [4]},
        "B": {"rows": [], "overlap": []},
        "C": {"rows": [], "overlap": []},
    }
    assert audit.match(report, "cartservice", [[a[1] - 1, b[0] + 1]])["B"][
        "overlap"
    ] == [1, 2]
    assert audit.match(report, "cartservice", [])["A"] == {
        "rows": [1, 2],
        "overlap": [],
    }


@pytest.mark.parametrize("span", [[2, 2], [4, 3], [-1, 1], [1, 2, 3], [True, 2], None])
def test_reject_invalid_spans(span):
    with pytest.raises(ValueError):
        audit.match(sample(), "frontend", [span])
