"""A synthetic dispatcher isolates decision order from the package-pinned offline checks."""

import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from test_cart_exclusion_repro import _parse
from test_cart_exclusion_retry_repro import _render
from test_cart_feedback import Call
from test_log_funnel import POD

from scripts import cart_retry_dispatch as dispatch


class Dispatcher:
    def __init__(self, damage=""):
        self.damage = damage
        self.backend = SimpleNamespace(fetch_pod_logs=None)
        self.tool_executor = SimpleNamespace(get_tool_by_name=lambda _: SimpleNamespace(_toolset=self.backend))
        self.ids = []

    def invoke(self, request, history, trace_span):
        args = json.loads(request.function.arguments)
        self.ids.append(request.id)
        repeated = any(c["result"]["params"] == args for c in history)
        if repeated:
            if self.damage == "duplicate":
                self.backend.fetch_pod_logs(SimpleNamespace(model_dump=lambda: args))
            status = "error"
            result = {"status": status, "params": args, "data": "", "error": "Refusing to run this tool call"}
            if self.damage == "other_failure":
                result["error"] = "bad input"
        else:
            if self.damage == "param" and history:
                args["limit"] += 1
            result = self.backend.fetch_pod_logs(SimpleNamespace(model_dump=lambda: args))
            status = result["status"]
            if self.damage == "history":
                history.append(result)
            if self.damage == "client":
                result["data"] += " "
        client = {"tool_call_id": request.id, "tool_name": request.function.name, "result": result}
        call = Call(client)
        call.result = SimpleNamespace(status=SimpleNamespace(value=status), error=result.get("error"))
        return call


def api(damage=""):
    runner = Dispatcher(damage)
    return SimpleNamespace(invoke=runner.invoke, structured_type=dict), runner


@pytest.fixture(autouse=True)
def synthetic(monkeypatch):
    monkeypatch.setattr(dispatch.pages, "_NOISE", 2)
    monkeypatch.setattr(dispatch.pages, "_POD", POD)
    monkeypatch.setattr(dispatch.pages, "_ARGS", {**dispatch.pages._ARGS, "pod_name": POD})
    monkeypatch.setattr(dispatch.retained, "_parse", _parse)
    monkeypatch.setattr(dispatch.pages, "_render", _render)


def test_six_indistinguishable_first_pages_and_one_retry_each():
    boundary, runner = api()
    report = dispatch.experiment(boundary, None)
    assert report["summary"] == {
        "runs": 9,
        "retried": 6,
        "backend_calls": 15,
        "repeats_blocked": 6,
        "with_new_rows": 3,
        "with_new_pairs": 2,
        "new_pairs": 18,
    }
    assert runner.ids == ["first", "narrow", "repeat"] * 6 + ["first"] * 3
    assert runner.backend.fetch_pod_logs is None
    rows = report["cases"]
    for case in ("quote", "convert"):
        assert rows[case]["after"] == case and rows[case]["paired"] == 9
    assert rows["conflict"]["added_rows"] == 9 and not rows["conflict"]["paired"]
    assert rows["conflict"]["after"] is None
    for case in ("probes", "health_in_description", "word_in_description"):
        assert rows[case]["after"] == "unpaired" and rows[case]["added_rows"] == 0
    for case in ("read", "fits", "displaces"):
        assert rows[case]["backend_calls"] == 1
    for value in (POD, "synthetic-", "health|ping", "ping|health", "request complete", "http.req", "rpc error"):
        assert value not in json.dumps(report)


@pytest.mark.parametrize("damage", ["duplicate", "history", "param", "other_failure", "client"])
def test_dispatch_or_history_drift_stops_the_experiment(damage):
    boundary, runner = api(damage)
    with pytest.raises(ValueError):
        dispatch._run(boundary, None, "quote")
    assert runner.backend.fetch_pod_logs is None


@pytest.mark.parametrize("change", ["clone", "old_order", "repeat", "changed", "new_identity"])
def test_source_identity_and_order_checked_on_retry(monkeypatch, change):
    def altered(logs, batch, args):
        rows, body, counts = _render(logs, batch, args)
        if args["exclude_filter"] == dispatch.controls._NARROW:
            if change == "clone":
                rows = deepcopy(rows)
            elif change == "old_order":
                rows[0], rows[1] = rows[1], rows[0]
            elif change == "repeat":
                rows.append(rows[0])
            elif change == "new_identity":
                rows[21] = deepcopy(rows[21])
            else:
                rows[0].content = "changed"
        return rows, body, counts

    monkeypatch.setattr(dispatch.pages, "_render", altered)
    with pytest.raises(ValueError):
        dispatch._run(api()[0], None, "quote")


def test_wrong_candidate_cannot_escape_the_scripted_comparison(monkeypatch):
    monkeypatch.setattr(dispatch.cart_exclusion_retry, "_candidate", lambda p, b: {**p, "limit": 999})
    boundary, runner = api()
    with pytest.raises(ValueError):
        dispatch._run(boundary, None, "quote")
    assert runner.ids == ["first"]


def test_no_file_replacement_or_private_error_detail(tmp_path, monkeypatch, capsys):
    out = tmp_path / "run.json"
    args = ["--source", str(tmp_path), "--out", str(out)]
    monkeypatch.setattr(dispatch.upstream, "load", lambda p: api()[0])
    monkeypatch.setattr(dispatch.pinned, "_load", lambda p: None)
    assert dispatch.main(args) == 0
    original = out.read_bytes()
    with pytest.raises(SystemExit):
        dispatch.main(args)
    assert out.read_bytes() == original

    def broken(p):
        raise ValueError("sensitive synthetic detail")

    monkeypatch.setattr(dispatch.upstream, "load", broken)
    other = tmp_path / "other.json"
    with pytest.raises(SystemExit):
        dispatch.main([*args[:-1], str(other)])
    assert not other.exists() and "sensitive" not in capsys.readouterr().err


def test_visible_pages_recover_only_the_same_requests_seen_on_the_first_page():
    boundary, runner = api()
    report = dispatch.experiment(boundary, None, evidence=True)
    assert report["version"] == 3 and report["summary"]["evidence"] == {
        "prior_unpaired": 54,
        "added_rows": 27,
        "resolved": 18,
        "unresolved": 27,
        "conflicts": 9,
    }
    assert runner.ids == ["first", "narrow", "repeat"] * 6 + ["first"] * 3
    for name in dispatch._STOP:
        assert "evidence" not in report["cases"][name]
    assert report["cases"]["quote"]["evidence"]["by_rpc"] == {"shippingservice.GetQuote": 9}
    assert report["cases"]["convert"]["evidence"]["by_rpc"] == {"currencyservice.Convert": 9}
    assert report["cases"]["conflict"]["evidence"]["conflicts"] == 9
    serialized = json.dumps(report, ensure_ascii=False)
    for private in (POD, "http.req.id", "example-", "exclude_filter", "ping failed"):
        assert private not in serialized


def test_case_expectations_cannot_replace_the_observed_pages(monkeypatch):
    monkeypatch.setattr(dispatch.cart_retry_evidence, "compare", lambda *_: None)
    with pytest.raises(ValueError, match="dispatch control"):
        dispatch._run(api()[0], None, "quote", evidence=True)
