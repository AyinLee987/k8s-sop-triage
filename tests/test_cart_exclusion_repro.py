"""In-memory exclusion controls. The hashed Holmes runner is checked separately."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_log_funnel import POD, page

from scripts import cart_exclusion_repro as controls
from triage import log_funnel


def _parse(api, wire, pod):
    records = []
    for i, line in enumerate(wire.splitlines()):
        prefix, _, content = line.split(" ", 2)
        assert prefix == f"[{pod}/server]"
        records.append(SimpleNamespace(timestamp_ms=i, container="server", content=content))
    return records


def _page(api, original, args):
    # Independent hand-coded expectation on known fields, no regular expressions.
    include, exclude = args["filter"], args["exclude_filter"]
    matched = [r for r in original if "http.resp.status" in r.content or "rpc error" in r.content]
    assert len(matched) == 39
    if exclude is None:
        rows = matched
    elif exclude == controls._PATH:
        rows = [r for r in matched if json.loads(r.content).get("http.req.path") not in ("/_healthz", "/ping")]
    else:
        assert exclude == "ping|health"
        rows = [r for r in matched if not any(term in r.content.lower() for term in ("ping", "health"))]
    expected, template = page(
        total=len(original),
        matched=39,
        excluded=39 - len(rows),
        available=len(rows),
        include=include,
        exclude=exclude,
        limit=args["limit"],
        window=False,
    )
    assert args == expected
    footer = template.split("\n", len(rows))[-1]
    text = "\n".join([*(r.content for r in rows), footer])
    return rows, text, log_funnel.filtering(args, text)


@pytest.fixture
def fixture(monkeypatch):
    monkeypatch.setattr(controls, "_NOISE", 3)
    monkeypatch.setattr(controls, "_POD", POD)
    monkeypatch.setattr(
        controls, "_ARGS", {**controls._ARGS, "pod_name": POD, "start_time": None, "end_time": None}
    )
    monkeypatch.setattr(controls.retained, "_parse", _parse)
    monkeypatch.setattr(controls, "_render", _page)


def test_four_control_outcomes_and_no_raw_fields(fixture):
    report = controls.experiment(None)
    assert report["summary"]["renders"] == 16
    assert report["summary"]["same_initial_response"] == ["quote", "convert", "probes"]
    cases = report["cases"]
    for name, rpc in (("quote", "shippingservice.GetQuote"), ("convert", "currencyservice.Convert")):
        assert cases[name]["broad"] == cases[name]["more_rows"] == cases["probes"]["broad"]
        assert cases[name]["broad"]["paired"] == 0 and cases[name]["broad"]["visible"] == 30
        assert (
            cases[name]["path_only"]
            == cases[name]["no_exclusion"]
            == {"visible": 39, "paired": 9, "caller": rpc, "excluded": 0, "probes_shown": 0}
        )
    assert cases["probes"]["path_only"] == cases["probes"]["broad"]
    assert cases["probes"]["no_exclusion"]["probes_shown"] == 9
    assert all(row["caller"] == "cartservice.GetCart" for row in cases["read"].values())
    text = json.dumps(report)
    for token in ("synthetic-", "http.req", "rpc error", "ping|health", "timestamp", "example-", POD):
        assert token not in text


@pytest.mark.parametrize("damage", ["same_count", "clone", "content", "count", "mutation", "clock", "limit"])
def test_matching_summary_does_not_compensate_for_source_or_page_changes(fixture, monkeypatch, damage):
    def wrong(api, original, args):
        shown, text, totals = _page(api, original, args)
        if damage == "same_count":
            shown[0] = original[0]
        elif damage == "clone":
            shown = deepcopy(shown)
        elif damage == "content":
            text = text.replace("background response", "other response", 1)
        elif damage == "count":
            totals["excluded"] += 1
        elif damage == "mutation":
            original[0].timestamp_ms += 1
        elif (
            damage == "clock"
            and any("probe" in r.content for r in original)
            or damage == "limit"
            and args["limit"] == 120
        ):
            text = text.replace("00:00:00Z", "00:00:01Z", 1)
        return shown, text, totals

    monkeypatch.setattr(controls, "_render", wrong)
    with pytest.raises(ValueError):
        controls.experiment(None)


def test_main_no_overwrite_no_raw_failures(fixture, monkeypatch, tmp_path, capsys):
    output = tmp_path / "test.json"

    def fail(source):
        raise ValueError("private source")

    monkeypatch.setattr(controls.pinned, "_load", fail)
    argv = ["--source", str(tmp_path), "--out", str(output)]
    with pytest.raises(SystemExit):
        controls.main(argv)
    assert not output.exists() and "private source" not in capsys.readouterr().err
    monkeypatch.setattr(controls.pinned, "_load", lambda source: None)
    assert controls.main(argv) == 0
    before = output.read_bytes()
    assert json.loads(before)["summary"] == json.loads(capsys.readouterr().out)
    with pytest.raises(SystemExit):
        controls.main(argv)
    assert output.read_bytes() == before
