"""Paired rows and source identity checks for the bounded exclusion edit."""

import json
from copy import deepcopy

import pytest
from test_cart_exclusion_repro import _parse
from test_cart_exclusion_retry import close_window
from test_log_funnel import POD, page

from scripts import cart_exclusion_retry_repro as controls
from triage import log_funnel


def _render(api, batch, args):
    eligible = []
    for row in batch:
        fields = json.loads(row.content)
        if "http.resp.status" not in fields and "error" not in fields:
            continue
        if "health" in row.content or fields.get("http.req.path") == "/ping":
            continue
        if args["exclude_filter"] == "ping|health" and "shipping" in row.content:
            continue
        if "ping failed" in row.content:
            continue
        eligible.append(row)
    n = len(eligible)
    shown = eligible[-args["limit"] :]
    params, template = page(
        total=len(batch),
        matched=39,
        excluded=39 - n,
        available=n,
        include=args["filter"],
        exclude=args["exclude_filter"],
        limit=args["limit"],
        window=False,
    )
    footer = template.split("\n", len(shown))[-1]
    params, text = close_window(
        params,
        "\n".join([*(r.content for r in shown), footer]),
        args["start_time"],
        args["end_time"],
        controls.pinned._at(17000).replace(".000", ""),
    )
    assert params == args
    return shown, text, log_funnel.filtering(params, text)


@pytest.fixture
def panel(monkeypatch):
    monkeypatch.setattr(controls.original, "_NOISE", 2)
    monkeypatch.setattr(controls.original, "_POD", POD)
    monkeypatch.setattr(controls.original, "_ARGS", {**controls.original._ARGS, "pod_name": POD})
    monkeypatch.setattr(controls.retained, "_parse", _parse)
    monkeypatch.setattr(controls.original, "_render", _render)


def test_limit_guard_prevents_displacing_the_oldest_pair(panel):
    result = controls.experiment(None)
    assert result["summary"] == {
        "runs": 8,
        "previews": 6,
        "restored_rows_in_previews": 27,
        "displaced_in_previews": 0,
        "identical_first_pages": ["quote", "convert", "probes", "word_in_description", "health_in_description"],
    }
    cases = result["cases"]
    before = {"cartservice.GetCart": 1, "unpaired": 9}
    assert cases["fits"]["before"] == cases["displaces"]["before"] == before
    assert cases["fits"]["after"] == {"cartservice.GetCart": 1, "shippingservice.GetQuote": 9}
    assert cases["displaces"]["after"] == {"unpaired": 1, "shippingservice.GetQuote": 9}
    assert cases["displaces"]["counterfactual_only"] and cases["displaces"]["lost_rows"] == 1
    assert not cases["fits"]["counterfactual_only"]
    for key in ("probes", "word_in_description", "health_in_description"):
        assert cases[key]["before"] == cases[key]["after"] == {"unpaired": 9}
        assert not cases[key]["counterfactual_only"]
    assert cases["read"]["action"] == "none"
    for secret in (POD, "http.req", "synthetic-", "ping|health", "rpc error", "timestamp"):
        assert secret not in json.dumps(result)


@pytest.mark.parametrize("change", ["clone", "duplicate", "mutate", "hide", "replace", "label"])
def test_changing_the_batch_or_losing_a_visible_row_fails_the_comparison(panel, monkeypatch, change):
    def damaged(api, batch, args):
        shown, text, counts = _render(api, batch, args)
        if args["exclude_filter"] == controls._NARROW:
            if change == "clone":
                shown = deepcopy(shown)
            elif change == "duplicate":
                shown[1] = shown[0]
            elif change == "mutate":
                batch[0].timestamp_ms += 1
            elif change == "hide":
                shown.pop()
            elif change == "replace":
                shown[-2] = batch[0]
            elif change == "label":
                text = text.replace("failed to get shipping quote", "unrecognized")
        return shown, text, counts

    monkeypatch.setattr(controls.original, "_render", damaged)
    with pytest.raises(ValueError):
        controls.experiment(None)


@pytest.mark.parametrize(
    "field", ["filter", "exclude_filter", "limit", "namespace", "pod_name", "end_time", "start_time"]
)
def test_no_unexpected_change_is_accepted(panel, monkeypatch, field):
    monkeypatch.setattr(
        controls.retry,
        "_candidate",
        lambda args, text: {**args, "exclude_filter": controls._NARROW, field: "changed"},
    )
    with pytest.raises(ValueError):
        controls.experiment(None)


def test_reports_are_exclusive_and_build_output_is_not_printed(panel, monkeypatch, tmp_path, capsys):
    def reject(_):
        raise RuntimeError("private")

    out = tmp_path / "synthetic.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    monkeypatch.setattr(controls.pinned, "_load", reject)
    with pytest.raises(SystemExit):
        controls.main(args)
    assert "private" not in capsys.readouterr().err and not out.exists()
    monkeypatch.setattr(controls.pinned, "_load", lambda _: None)
    assert controls.main(args) == 0
    before = out.read_bytes()
    assert json.loads(capsys.readouterr().out) == json.loads(before)["summary"]
    with pytest.raises(SystemExit):
        controls.main(args)
    assert out.read_bytes() == before
