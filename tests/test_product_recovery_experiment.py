"""Paired HTML and frontend events built in a temporary directory, without the Go runtime."""

import json

import pytest
from test_product_page import DEFAULT_PRODUCT, PRODUCTS, page
from test_product_recovery import DUPLICATE, SECOND, START
from test_product_review import DETAIL, LIST, PRIVATE, events, log_bytes

from experiments.business.catalog_path import _PRODUCT_CASES, _check_recovery_capture

CASES = {
    "zero": ((), None),
    "one": (PRODUCTS[:1], None),
    "five": (PRODUCTS, None),
    "recommendation_error": ((), LIST),
    "detail_3_error": ((), DETAIL),
    "detail_5_error": ((), DETAIL),
    "primary_error": ((), None),
    "duplicate": (DUPLICATE, None),
}


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf8")


@pytest.fixture
def capture(tmp_path):
    assert tuple(CASES) == _PRODUCT_CASES
    windows = {}
    for i, phase in enumerate(("before", "after")):
        directory = tmp_path / phase
        directory.mkdir()
        start = START + i * 60 * SECOND
        windows[phase] = {"start_ns": start, "stop_ns": start + 60 * SECOND}
        session = f"b05e0001-1234-4000-a222-{i:012}"
        index = []
        for j, (case, (cards, error)) in enumerate(CASES.items()):
            request = f"51515151-abcd-4000-8000-{8 * i + j:012}"
            code = 500 if case == "primary_error" else 200
            body = page(session, cards, request=request).encode() if code == 200 else b"private-error-page"
            rows = events(body, error)
            for row in rows:
                row.update({"session": session, "http.req.id": request})
                row["timestamp"] = row["timestamp"].replace("01:02:", f"01:0{i + 2}:")
            rows[-1]["http.resp.status"] = code
            (directory / f"{case}.html").write_bytes(body)
            (directory / f"{case}.jsonl").write_bytes(log_bytes(rows))
            index.append({"case": case, "http_status": code, "displayed": len(cards)})
        _write(directory / "index.json", index)
    _write(tmp_path / "windows.json", windows)
    return tmp_path


def test_cross_all_pairs_without_counting_unreadable_pages_as_recovery(capture, capsys):
    from experiments.business.product_recovery import measure

    _check_recovery_capture(capture, 16)
    report = measure(capture)
    assert report["pairs"] == 64
    assert report["transitions"] == {
        "persistent": 36,
        "restored": 6,
        "regressed": 6,
        "stable": 1,
        "unknown": 15,
    }
    streams = capsys.readouterr()
    exported = json.dumps(report, ensure_ascii=False, allow_nan=False) + streams.out + streams.err
    for private in (
        PRIVATE,
        DEFAULT_PRODUCT,
        *PRODUCTS,
        "b05e0001-",
        "51515151-abcd",
        "request complete",
        "failed to get product recommendations",
        "private-error-page",
        "Sample item",
        "2025-03-01",
        "http.req.id",
    ):
        assert private not in exported


@pytest.mark.parametrize("count", [15, 17, 16.0, True])
def test_capture_count_is_exact(capture, count):
    with pytest.raises(ValueError):
        _check_recovery_capture(capture, count)


@pytest.mark.parametrize("damage", ["overlap", "empty", "extra_phase", "extra_field", "bool", "upper_bound"])
def test_strict_windows_cover_all_events_without_overlap(capture, damage):
    path = capture / "windows.json"
    windows = json.loads(path.read_bytes())
    if damage == "overlap":
        windows["after"]["start_ns"] = windows["before"]["stop_ns"] - 1
    elif damage == "empty":
        windows["before"]["stop_ns"] = START
    elif damage == "extra_phase":
        windows["unexpected"] = windows["before"]
    elif damage == "extra_field":
        windows["before"]["phase"] = "before"
    elif damage == "bool":
        windows["before"]["start_ns"] = True
    else:
        # Exactly the final probe completion, which is excluded by the half-open interval.
        windows["before"]["stop_ns"] = START + 4 * SECOND + 1
    _write(path, windows)
    with pytest.raises(ValueError):
        _check_recovery_capture(capture, 16)


@pytest.mark.parametrize(
    "damage", ["count", "order", "unexpected_ok", "status_type", "empty_html", "empty_log", "bad_time"]
)
def test_each_phase_needs_the_complete_expected_index_and_artifacts(capture, damage):
    folder = capture / "after"
    index = folder / "index.json"
    rows = json.loads(index.read_bytes())
    if damage == "count":
        rows.pop()
    elif damage == "order":
        rows[0], rows[1] = rows[1], rows[0]
    elif damage == "unexpected_ok":
        rows[6]["http_status"] = 200
    elif damage == "status_type":
        rows[2]["http_status"] = 200.0
    elif damage == "empty_html":
        (folder / "duplicate.html").write_bytes(b"")
    elif damage == "empty_log":
        (folder / "five.jsonl").write_bytes(b"")
    else:
        (folder / "one.jsonl").write_bytes(b'{"timestamp":"invalid"}')
    _write(index, rows)
    with pytest.raises(ValueError):
        _check_recovery_capture(capture, 16)


@pytest.mark.parametrize("phase", ["before", "after"])
@pytest.mark.parametrize("left,right", [("detail_3_error", "detail_5_error"), ("zero", "recommendation_error")])
def test_same_session_and_equal_page_length_cannot_justify_a_swapped_log(capture, phase, left, right):
    from experiments.business.product_recovery import measure

    directory = capture / phase
    assert (directory / f"{left}.html").stat().st_size == (directory / f"{right}.html").stat().st_size
    a, b = (directory / f"{case}.jsonl" for case in (left, right))
    first, second = a.read_bytes(), b.read_bytes()
    a.write_bytes(second)
    b.write_bytes(first)
    _check_recovery_capture(capture, 16)
    with pytest.raises(ValueError):
        measure(capture)
