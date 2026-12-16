"""Joint observation requirements on the fixed five-case synthetic quote panel."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_cart_route_guards import rows

from experiments.business import cart_route as route


def test_pair_counts_exclude_the_success_control_and_do_not_count_repeats():
    report = route.measure(rows())
    assert report["natural_dispatch"] == ["payment", "recommendation"]
    assert report["copied_description"] == ["interceptor", "handler"]
    assert report["same_client_evidence"] == report["natural_dispatch"] + report["copied_description"]
    for name in report["same_client_evidence"]:
        item = report["cases"][name]
        assert item["identified"] == {"rpc": "shippingservice.GetQuote", "code": "Unimplemented"}
        assert item["http"] == 500 and item["calls"] == 4
    ok = report["cases"]["ok"]
    assert ok["identified"] is None and ok["http"] == 200 and ok["calls"] == 5
    sep = report["separation"]
    assert sep["pairs"] == 6
    assert len(sep["comparisons"]) == 16
    counts = {tuple(item["fields"]): item["distinct_pairs"] for item in sep["comparisons"]}
    assert len(counts) == 16
    assert counts[()] == counts["tap",] == 0
    assert counts["registered",] == 5
    assert counts["intercepted",] == 4
    assert counts["handled",] == 3
    assert counts["registered", "intercepted"] == 5
    assert counts["tap", "intercepted", "handled"] == 5
    assert counts["registered", "handled"] == 6
    assert sep["smallest_complete_sets"] == [["registered", "handled"]]


def test_separation_counts_unique_values_and_keeps_all_minima():
    fields = ("registered", "tap", "intercepted", "handled")
    inputs = [dict(zip(fields, a, strict=True)) for a in [(0, 0, 1, 1), (1, 1, 0, 0), (2, 1, 1, 1)]]
    assert route._separation(inputs)["smallest_complete_sets"] == [["registered"]]
    inputs[2]["registered"] = 0
    assert route._separation(inputs)["smallest_complete_sets"] == [
        ["registered", "tap"],
        ["tap", "intercepted"],
        ["tap", "handled"],
    ]
    inputs.append(dict(inputs[0]))
    assert route._separation(inputs)["smallest_complete_sets"] == []


def test_cart_identifier_is_independently_compared_to_client_calls(monkeypatch):
    seen = []
    classify = route.identify

    def identify(*args):
        seen.append(args)
        return classify(*args)

    monkeypatch.setattr(route, "identify", identify)
    route.measure(rows())
    assert seen == [("GET", "/cart", r["http"], r["error"]) for r in rows()]
    monkeypatch.setattr(route, "identify", lambda *_: None)
    with pytest.raises(ValueError):
        route.measure(rows())


@pytest.mark.parametrize("repeats", [0, 21, True, "3", None, 1.5])
def test_bad_counts_never_start_the_fixture(monkeypatch, repeats):
    monkeypatch.setattr(route, "capture", lambda _: pytest.fail("fixture started"))
    with pytest.raises(ValueError):
        route.run(Path("source"), repeats)


def test_only_the_pinned_fixture_and_matching_output_channel(monkeypatch):
    marker = object()
    expected = Path("fixture")

    @contextmanager
    def fixture(source, name):
        assert source == expected and name == "TestCartQuoteRoute"
        yield None, marker

    def read(proc, name, prefix):
        assert proc is marker and name == "TestCartQuoteRoute" and prefix == "CART_ROUTE "
        return rows()

    monkeypatch.setattr(route.catalog_path, "_run_fixture", fixture)
    monkeypatch.setattr(route.catalog_path, "_read_result", read)
    assert route.capture(expected) == rows()


def test_repeat_mismatch_including_bool_and_int_stops_run(monkeypatch):
    changed = rows()
    changed[1]["tap"] = True
    batches = iter([rows(), rows(), changed])
    monkeypatch.setattr(route, "capture", lambda _: next(batches))
    with pytest.raises(ValueError):
        route.run(Path("source"), 3)


def test_cli_saves_aggregate_only_and_never_overwrites(tmp_path, monkeypatch, capsys):
    seen = []

    def capture(path):
        seen.append(path)
        return rows()

    monkeypatch.setattr(route, "capture", capture)
    out = tmp_path / "route.json"
    args = ["--source", str(tmp_path), "--out", str(out), "--repeats", "3"]
    assert route.main(args) == 0
    assert json.loads(capsys.readouterr().out) == {"runs": 3, "controls": 5, "pairs": 6}
    data = out.read_bytes()
    assert b"hipstershop" not in data and b"unknown service" not in data
    assert json.loads(data) == {
        "version": 1,
        "synthetic": True,
        "revision": route.upstream.REVISION,
        "repeats": 3,
        **route.measure(rows()),
    }
    with pytest.raises(SystemExit):
        route.main(args)
    assert out.read_bytes() == data and seen == [tmp_path] * 3


def test_failed_fixture_does_not_emit_a_partial_report_or_build_output(monkeypatch, tmp_path, capsys):
    out = tmp_path / "route.json"

    def capture(_):
        raise RuntimeError("sensitive diagnostic")

    monkeypatch.setattr(route, "capture", capture)
    with pytest.raises(SystemExit) as exc:
        route.main(["--source", str(tmp_path), "--out", str(out)])
    output = capsys.readouterr()
    assert exc.value.code == 2 and not output.out and "sensitive" not in output.err and not out.exists()
