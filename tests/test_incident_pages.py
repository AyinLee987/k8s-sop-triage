"""Synthetic frozen incident pages. No data files or cluster required."""

import copy
import importlib
import sys
from pathlib import Path

import pytest

from triage import incident_pages as pages
from triage import incident_query

EMPTY = {"ranges": [], "next_args": None, "remaining": 0}
LOG = {"command": "logs demo"}


def corpus(server, agent=""):
    return {
        "resources": {
            "pods": [
                {
                    "metadata": {"name": "demo"},
                    "spec": {"containers": [{"name": "server"}, {"name": "agent"}]},
                }
            ],
            "services": [
                {"metadata": {"name": "a"}},
                {"metadata": {"name": "b"}},
            ],
        },
        "logs": {"demo agent": agent, "demo server": server},
    }


def test_import_as_standalone_reader(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(pages.__file__).parent))
    for name in ("incident_query", "incident_pages"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    try:
        direct = importlib.import_module("incident_pages")
        assert direct.LIMIT_BYTES == pages.LIMIT_BYTES == 480_000
        assert direct.query(corpus("test"), LOG) == (True, "test")
    finally:
        sys.modules.pop("incident_query", None)
        sys.modules.pop("incident_pages", None)


@pytest.mark.parametrize(
    "args,ranges",
    [
        (LOG, [[1, 6]]),
        ({"command": "logs demo agent"}, [[1, 2]]),
        ({**LOG, "include": "same"}, [[1, 2], [4, 4], [6, 6]]),
        ({**LOG, "include": "same", "skip": -3, "take": 2}, [[2, 2], [4, 4]]),
        ({**LOG, "skip": -99, "take": 1}, [[1, 1]]),
        ({**LOG, "take": -1}, []),
        ({**LOG, "take": 0}, []),
        ({**LOG, "skip": 99}, []),
        ({**LOG, "include": "absent"}, []),
        ({"command": "services", "skip": 1}, [[2, 2]]),
        ({"command": "services b"}, [[1, 1]]),
        ({"command": "logs dem"}, []),
        ({"command": "logs demo missing"}, []),
        ({**LOG, "skip": True}, []),
        ({**LOG, "unknown": "x"}, []),
        (None, []),
    ],
)
def test_same_as_bridge_unpaged(args, ranges):
    source = corpus("same\nsame\nother\nsame", "other\nsame\n")
    expected = incident_query.query(source, args)
    assert pages.query(source, args) == expected
    assert pages.describe(source, args) == (*expected, {**EMPTY, "ranges": ranges})


def test_literal_empty_sentinel_has_a_source_line():
    assert pages.describe(corpus(""), LOG) == (True, "(no rows)", EMPTY)
    assert pages.describe(corpus("(no rows)"), LOG) == (
        True,
        "(no rows)",
        {**EMPTY, "ranges": [[1, 1]]},
    )


def test_large_resources_never_paginate():
    source = corpus("")
    source["resources"]["services"][1]["label"] = "x" * pages.LIMIT_BYTES
    args = {"command": "services"}
    assert pages.describe(source, args) == (
        *incident_query.query(source, args),
        {**EMPTY, "ranges": [[1, 2]]},
    )


def test_exact_utf8_limit_and_one_more_byte():
    body = "行" * 80_000 + "\n" + "b" * 239_999
    assert pages.query(corpus(body), LOG) == (True, body)
    ok, text, meta = pages.describe(corpus(body + "c"), LOG)
    assert ok and text == "行" * 80_000 + "\n# oncall-page skip=1 remaining=1"
    assert meta == {"ranges": [[1, 1]], "remaining": 1, "next_args": {**LOG, "skip": 1}}


def test_maximum_complete_line_with_footer():
    footer = "\n# oncall-page skip=1 remaining=1"
    first = "a" * (pages.LIMIT_BYTES - len(footer))
    suffix = "\n" + "b" * 50
    assert pages.query(corpus(first + suffix), LOG) == (True, first + footer)
    for body in (first + "x" + suffix, "行" * 160_001):
        ok, text, meta = pages.describe(corpus(body), LOG)
        assert not ok and "too large" in text and meta == EMPTY


@pytest.mark.parametrize("take", [4, 99, None])
@pytest.mark.parametrize("skip", [1, -5])
def test_reassemble_multicontainer_filtered_pages(skip, take):
    rows = [f"#{i} " + "中" * 63_000 for i in range(6)]
    source = corpus(
        "\n".join([rows[0], rows[1], "miss", rows[2]]),
        "\n".join([rows[3], "miss", rows[4], rows[5]]),
    )
    args = {"command": " logs  demo ", "include": "#", "skip": skip}
    if take is not None:
        args["take"] = take
    original = copy.deepcopy((source, args))
    request = args
    expected_rows = rows[1:][:take]
    result = []
    spans = [[[2, 2], [4, 4]], [[5, 5], [7, 7]], [[8, 8]]]
    for i in range(0, len(expected_rows), 2):
        ok, text, meta = pages.describe(source, request)
        assert ok and len(text.encode()) <= pages.LIMIT_BYTES
        assert pages.query(source, request) == (True, text)
        assert meta["ranges"] == spans[i // 2]
        remaining = max(0, len(expected_rows) - i - 2)
        assert meta["remaining"] == remaining
        if remaining:
            expected_next = {**args, "skip": 3 + i}
            footer = f"# oncall-page skip={3 + i} remaining={remaining}"
            if take is not None:
                expected_next["take"] = take - i - 2
                footer += f" take={take - i - 2}"
            assert meta["next_args"] == expected_next
            text, actual = text.rsplit("\n", 1)
            assert actual == footer
        else:
            assert meta["next_args"] is None
        result.append(text)
        request = meta["next_args"]
    assert request is None
    assert "\n".join(result) == incident_query.query(source, args)[1]
    assert (source, args) == original


def test_empty_include_is_preserved_and_skip_clamps():
    source = corpus("a" * 300_000 + "\n" + "b" * 300_000)
    args = {**LOG, "include": "", "skip": -100}
    _, _, meta = pages.describe(source, args)
    assert meta["next_args"] == {**args, "skip": 1}
    assert pages.query(source, meta["next_args"]) == (True, "b" * 300_000)
