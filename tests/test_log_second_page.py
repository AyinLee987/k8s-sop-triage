"""Synthetic rows only, with no reviewer, diagnosis, archive or backend."""

from dataclasses import FrozenInstanceError

import pytest

from triage import log_second_page as second


@pytest.mark.parametrize(
    "strategy,expected",
    [
        ("expand", (3, 4, 5, 6)),
        ("alarm", (2, 4, 5, 6)),
        ("previous", (1, 2, 3, 4)),
    ],
)
def test_overlapping_controls_and_adjacent_earlier_rows(strategy, expected):
    lines = ["fatal", "plain", "ERROR", "no match", "warning", "critical", "failed"]
    body = "\r\n".join(lines) + "\r\n"
    page = second.plan(body, 2, strategy)
    assert page.first == (5, 6)
    assert page.indexes == expected
    assert page.extract(body) == "\n".join(lines[i] for i in expected)
    assert page.bytes == len(page.extract(body).encode("utf8"))


def test_diverse_only_orders_preceding_rows_and_never_uses_review_signals(monkeypatch):
    lines = [
        "  private opening  ",
        '{"message":"ok","http.resp.took_ms":950}',
        "warning",
        "plain",
        "plain",
        "previous",
        "failed first-screen row",
        "last row",
    ]
    body = "\n".join(lines)
    preview = second.log_preview
    order = preview._order
    expected = tuple(sorted(list(dict.fromkeys(order(lines[:-2], "diverse")))[:4]))
    calls = []

    def observed(rows, policy):
        calls.append((rows, policy))
        yield from order(rows, policy)

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected fallback or scoring signal")

    monkeypatch.setattr(preview, "_order", observed)
    for name in ("log_signals", "failed_pairs", "observations", "select"):
        monkeypatch.setattr(preview, name, forbidden)
    page = second.plan(body, 2, "diverse")
    assert calls == [(lines[:-2], "diverse")]
    assert page.indexes == expected and len(expected) == 4
    assert page.extract(body).startswith("  private opening  \n")
    assert set(page.first).isdisjoint(page.indexes)


def test_duplicate_positions_are_free_but_repeated_text_retains_separate_coordinates(monkeypatch):
    body = "\n".join(["same"] * 7)
    monkeypatch.setattr(second.log_preview, "_order", lambda *_: iter((0, 4, 4, 0, 3, 3, 1, 2)))
    assert second.plan(body, 2, "diverse").indexes == (0, 1, 3, 4)
    page = second.plan(body, 2, "diverse", byte_cap=14)
    assert page.indexes == (0, 3, 4) and page.bytes == 14
    assert page.extract(body) == "same\nsame\nsame"


@pytest.mark.parametrize(
    "strategy,lines,n,cap,expected",
    [
        ("previous", ["a", "long row", "好", "shown"], 1, 5, (2,)),
        ("previous", ["a", "long row", "好", "shown"], 1, 2, ()),
        ("expand", ["a", "b", "long row", "x"], 2, 4, (3,)),
        ("alarm", ["fatal", "error overly long", "x"], 1, 5, ()),
        ("diverse", ["é", "a", "long row", "x", "y"], 2, 5, (0,)),
        ("diverse", ["é", "a", "long row", "x", "y"], 2, 1, ()),
        ("expand", ["a", "b", "猫", "🛒"], 1, 7, (3,)),
        ("expand", ["a", "b", "猫", "🛒"], 1, 8, (2, 3)),
    ],
)
def test_stop_at_first_oversized_row_in_priority_order(strategy, lines, n, cap, expected):
    body = "\n".join(lines)
    page = second.plan(body, n, strategy, byte_cap=cap)
    assert page.first == tuple(range(len(lines) - n, len(lines)))
    assert page.indexes == expected
    assert page.bytes == len(page.extract(body).encode("utf8")) <= cap


@pytest.mark.parametrize("strategy", second.STRATEGIES)
def test_short_prefix_no_alarm_and_zero_budget(strategy):
    body = "a\nb\nc"
    page = second.plan(body, 2, strategy)
    assert page.first == (1, 2)
    assert page.indexes == {"expand": (0, 1, 2), "alarm": ()}.get(strategy, (0,))
    empty = second.plan(body, 2, strategy, byte_cap=0)
    assert empty.first == page.first
    assert empty.bytes == 0 and empty.indexes == () and empty.extract(body) == ""


def test_source_fingerprint_also_protects_unselected_rows_and_original_line_separators():
    body = "private A\nprivate B\nprivate C\nprivate D"
    page = second.plan(body, 1, "previous")
    assert page == second.plan(body, 1, "previous")
    assert page.indexes == (1, 2)
    assert "private" not in repr(page)
    assert not hasattr(page, "__dict__")
    with pytest.raises(FrozenInstanceError):
        page.indexes = (0,)
    for changed in (
        body.replace("A", "X"),
        body.replace("D", "X"),
        body.replace("\n", "\r\n"),
        body + "\n",
        None,
        b"private",
    ):
        with pytest.raises(ValueError) as error:
            page.extract(changed)
        assert "private" not in str(error.value)


@pytest.mark.parametrize("bad", [None, True, False, 1.0, -1, "1", {}, []])
def test_strict_argument_types(bad):
    with pytest.raises(ValueError):
        second.plan("a\nb", bad, "expand")
    with pytest.raises(ValueError):
        second.plan("a\nb", 1, bad)
    if bad is not None:
        with pytest.raises(ValueError):
            second.plan("a\nb", 1, "alarm", byte_cap=bad)


def test_incomplete_or_invalid_body_and_unsupported_input():
    footer = "\n" + "=" * 80 + "\nLOG QUERY METADATA\n" + "=" * 80 + "\n"
    for body in (
        None,
        True,
        b"x\ny",
        [],
        {},
        "",
        "a",
        "a\n",
        "\nabc",
        "a\n \nb",
        "x\n\n",
        "\ud800\nprivate",
        "a\nb" + footer,
        second.log_preview.TRUNCATION_PREFIX + "\nprivate",
    ):
        with pytest.raises(ValueError) as error:
            second.plan(body, 1, "previous")
        assert "private" not in str(error.value)
    for n in (0, 2, 3):
        with pytest.raises(ValueError):
            second.plan("a\nb", n, "expand")
    for method in ("tail", "guarded", "DIVERSE", "Expand", ""):
        with pytest.raises(ValueError):
            second.plan("a\nb", 1, method)


def test_line_and_encoded_size_bounds_are_inclusive_and_apply_before_selection():
    rows = "a\n" * second.MAX_LINES
    assert second.plan(rows, 1, "previous").first == (second.MAX_LINES - 1,)
    exact = "é" * (second.MAX_BYTES // 2 - 1) + "\na"
    assert second.plan(exact, 1, "previous").bytes == second.MAX_BYTES - 2
    for body in (rows + "a", exact + "a"):
        with pytest.raises(ValueError):
            second.plan(body, 1, "expand", byte_cap=0)
