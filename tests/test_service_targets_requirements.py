"""Synthetic queries only. Reference values must never become service observations."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_targets_history import _service, history
from test_service_targets_projection import _page, _slice

from scripts import service_requirements as cli
from triage import service_requirements as req
from triage import service_targets


def _inspect(raw):
    original = deepcopy(raw)
    view = req.inspect(raw)
    assert raw == original and view["state"] == "ready"
    baseline = service_targets.inspect(raw)
    assert len(view["pages"]) == len(baseline["rows"])
    for page, row in zip(view["pages"], baseline["rows"], strict=True):
        assert all(row[k] == page[k] for k in ("state", "call", "turn", "visible_from"))
        for group, old in zip(page["items"], row["items"], strict=True):
            assert group["service"] == old["service"]
            assert all(old[k] == group["first"][k] for k in ("selector", "mapping", "service_calls"))
            assert group["first"]["observed_matches"] == (old["counts"] and old["counts"]["target_ready"])
    serialized = json.dumps(view, allow_nan=False)
    for key in ("192.0.2.", "private-", ".metadata", ".ports", "tool_call_id", "8080", "9090"):
        assert key not in serialized
    return view


def _single(raw):
    [page] = _inspect(raw)["pages"]
    [item] = page["items"]
    return item


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("order", ["prior", "same_decision", "while_pending", "future", "late"])
def test_actual_visibility_is_the_only_cutoff_for_a_service_mapping(reverse, order):
    item = _single(history(order, reverse=reverse))
    assert item["reference"]["target_ready"] == 1
    if order in ("late", "future"):
        assert item["first"]["need"] == "service" and item["first"]["observed_matches"] is None
        [now] = item["later"]
        assert now["visible_from"] == (4 if order == "late" else 3)
    else:
        assert not item["later"]
        now = item["first"]
    assert now["need"] == "matched" and now["observed_matches"] == 1
    assert now["service_calls"] == [2 if reverse else 1]


@pytest.mark.parametrize("same_turn", [True, False])
def test_conflicting_service_cannot_silently_overwrite_a_prior_or_parallel_report(same_turn):
    raw = history("future")
    q, m, call = _service("private-later", ports="different")
    raw["tool_calls"].append(call)
    if same_turn:
        raw["messages"][2]["tool_calls"].extend(q["tool_calls"])
        raw["messages"].insert(3, m)
    else:
        raw["messages"][-1:-1] = [q, m]
    view = _inspect(raw)
    [group] = view["pages"][0]["items"]
    assert group["first"]["need"] == "service"
    steps = group["later"]
    assert [s["need"] for s in steps] == (["review_mapping"] if same_turn else ["matched", "review_mapping"])
    assert steps[-1]["mapping"] == "conflict" and steps[-1]["observed_matches"] is None
    counts = req.cohort({"run": view})
    assert counts["later_groups"] == counts["changed_groups"] == 1
    assert counts["final"] == {"review_mapping": 1}


def _replace_page(raw, pair):
    a, b, call = _exchange(*pair, "private-endpoints")
    raw["messages"][2:4] = [a, b]
    raw["tool_calls"][1] = call
    return raw


@pytest.mark.parametrize(
    "ports,need", [("full", "slice"), ("partial", "both"), ("absent", "both"), ("different", "review_mapping")]
)
def test_slice_gaps_are_independent_of_service_coverage(ports, need):
    p, d = _page()
    p["jq_expr"] = p["jq_expr"].replace("p:.ports", "p:[.ports[]?|{number:.port,transport:.protocol}]")
    d["results"][0]["p"] = [{"number": 8080, "transport": "TCP"}]
    view = _inspect(_replace_page(history(ports=ports), (p, d)))
    [page] = view["pages"]
    assert page["missing_fields"] == ["name"] and page["slice_ports"]
    [item] = page["items"]
    assert item["reference"]["target_unresolved"] == 1 and item["first"]["need"] == need


def test_member_ports_do_not_fill_slice_and_a_different_selector_survives_a_match():
    p, d = _page()
    p["jq_expr"] = (
        p["jq_expr"].replace(",p:.ports", "").replace("r:.conditions.ready", "r:.conditions.ready,inner:.ports")
    )
    row = d["results"][0]
    del row["p"]
    row["e"][0]["inner"] = None
    view = _inspect(_replace_page(history(), (p, d)))
    assert req.cohort({"x": view})["slice_projection"] == {"nested_only": 1}
    item = _single(history(app="cartservice"))
    assert item["first"]["need"] == "matched" and item["first"]["selector"] == "different"


def test_never_fill_a_missing_service_by_alias_or_a_not_ready_port_from_a_sibling():
    assert not _single(history("future", name="frontend-external"))["later"]
    assert _single(history(swapped=True))["first"]["need"] == "review_difference"
    item = _single(_replace_page(history(), _page(_slice(ready=False))))
    assert item["first"]["need"] == "review_members"


def test_same_name_receipt_with_disagreeing_body_cannot_repair_an_earlier_gap():
    raw = history("future")
    raw["tool_calls"][0]["result"]["data"] = "{}"
    item = _single(raw)
    assert item["first"]["need"] == "service" and not item["later"]


def test_whitelisted_cli_excludes_unknown_runs_and_abstains_on_bad_identity(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    source = tmp_path / "FL02-r1.json"
    raw = history("future")
    source.write_text(json.dumps(raw), encoding="utf8")
    cli.main(["--run", "FL02-r1", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["summary"]["initial"] == {"service": 1} and data["summary"]["final"] == {"matched": 1}
    assert "第 3 轮再核对" in cli.render(data)
    with pytest.raises(ValueError):
        cli.collect("outside")
    raw["tool_calls"][1]["tool_call_id"] = raw["tool_calls"][0]["tool_call_id"]
    source.write_text(json.dumps(raw), encoding="utf8")
    with pytest.raises(SystemExit):
        cli.main(["--run", "FL02-r1"])
    io = capsys.readouterr()
    assert not io.out and "private" not in io.err and str(tmp_path) not in io.err
