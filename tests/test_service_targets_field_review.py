"""The additional Service evidence is optional, row-local and bounded by the original cutoff."""

import json
from copy import deepcopy

import pytest
from test_endpoint_overlap_review import _exchange
from test_service_projection_guards import base
from test_service_targets_history import FRONT, PORT, history

from scripts import service_requirements as cli
from triage import service_preview, service_requirements


def _alias(cid, *, app=FRONT, name=FRONT, full=True):
    params, data = base()
    row = {"name": name, "sel": {"app": app}}
    if full:
        shape = "port:.spec.ports"
        row["port"] = [PORT.copy()]
    else:
        shape = "ports:[.spec.ports[]|{port,target:.targetPort}]"
        row["ports"] = [{"port": 80, "target": 8080}]
    params["jq_expr"] = ".items[]|{name:.metadata.name,sel:.spec.selector," + shape + "}"
    data["results"] = [row]
    return _exchange(params, data, cid)


def _case(order, *, reverse=False, **options):
    raw = history(order, reverse=reverse)
    q, m, call = _alias("private-service", **options)
    for msg in raw["messages"]:
        for i, request in enumerate(msg.get("tool_calls", [])):
            if request["id"] == call["tool_call_id"]:
                msg["tool_calls"][i] = q["tool_calls"][0]
        if msg.get("tool_call_id") == call["tool_call_id"]:
            msg.update(m)
    raw["tool_calls"][int(reverse)] = call
    return raw


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("order", ["prior", "same_decision", "while_pending", "future", "late"])
@pytest.mark.parametrize("full", [True, False])
def test_original_and_supplement_compare_same_turn_without_peeking(order, reverse, full):
    raw = _case(order, reverse=reverse, full=full)
    before = deepcopy(raw)
    view = service_requirements.inspect(raw, review_fields=True)
    assert raw == before
    assert service_requirements.impact({"run": view}) == {
        "groups": 1,
        "selector": 1,
        "mapping": 1,
        "need": int(full),
    }
    [page] = view["pages"]
    [group] = page["items"]
    call = 1 if reverse else 2
    original = service_preview.preview(raw, call, FRONT)
    assert original["need"] == "service" and original["basis"] == []
    assert "supplemental" not in original
    if order in ("future", "late"):
        assert len(group["later"]) == 1
        check = group["later"][0]
        early = service_preview.preview(raw, call, FRONT, through=check["visible_from"] - 1, review_fields=True)
        assert early == service_preview.preview(raw, call, FRONT, through=early["through"])
        assert "original" not in group["first"]
    else:
        assert not group["later"]
        check = group["first"]
    assert check["original"] == {"need": "service", "selector": "unknown", "mapping": "no_service"}
    preview = service_preview.preview(raw, call, FRONT, review_fields=True)
    assert preview["need"] == ("matched" if full else "service")
    assert len(preview["drafts"]) == int(not full)
    assert preview["original"] == check["original"]
    assert preview["supplemental"] == [
        {"call": 3 - call, "fields": ["selector_alias", "ports_alias" if full else "target_alias"]}
    ]
    assert "private-" not in json.dumps(view)
    assert raw == before


@pytest.mark.parametrize("same_turn", [True, False])
def test_conflict_survives_a_matching_later_alias_and_counts_once(same_turn):
    raw = history("future")
    for app in ("cartservice", FRONT):
        q, m, call = _alias("private-" + app, app=app)
        raw["tool_calls"].append(call)
        if same_turn:
            raw["messages"][2]["tool_calls"].extend(q["tool_calls"])
            raw["messages"].insert(3, m)
        else:
            raw["messages"][-1:-1] = [q, m]
    view = service_requirements.inspect(raw, review_fields=True)
    assert service_requirements.impact({"x": view}) == {"groups": 1, "mapping": 1, "selector": 1, "need": 1}
    steps = view["pages"][0]["items"][0]["later"]
    assert len(steps) == (1 if same_turn else 3)
    last = steps[-1]
    assert last["selector"] == last["mapping"] == "conflict"
    assert last["need"] == "review_mapping" and last["original"]["need"] == "matched"
    assert "选择器" in cli.render({"summary": service_requirements.cohort({"x": view}), "runs": {"x": view}})


@pytest.mark.parametrize("defect", ["different_service", "unbound", "different_source"])
def test_ineligible_alias_does_not_create_a_checkpoint(defect):
    raw = _case("future", name="frontend-external" if defect == "different_service" else FRONT)
    if defect == "unbound":
        raw["tool_calls"][0]["result"]["images"] = ["private"]
    if defect == "different_source":
        raw["tool_calls"][0]["result"]["params"]["jq_expr"] = ".items"
    actual = service_requirements.inspect(raw, review_fields=True)
    assert actual == service_requirements.inspect(raw)
    assert not service_requirements.impact({"x": actual})["groups"]


def test_cli_discloses_added_basis_and_preserves_selector_warning(tmp_path, monkeypatch, capsys):
    raw = _case("future", app="paymentservice")
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    path = tmp_path / "FL02-r1.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    args = ["--run", "FL02-r1", "--review-fields"]
    cli.main(args)
    assert "1 组新增观测" in capsys.readouterr().out
    cli.main(args + ["--json"])
    report = json.loads(capsys.readouterr().out)
    assert report["version"] == 2 and report["summary"]["impact"]["need"] == 1
    preview = args + ["--preview", "--call", "2", "--service", FRONT]
    cli.main(preview + ["--through", "2"])
    assert "补充字段" not in capsys.readouterr().out
    cli.main(preview)
    out = capsys.readouterr().out
    assert "目标端口匹配" in out and "选择器" in out and "#1 来自补充字段" in out
    assert json.loads(path.read_bytes()) == raw
