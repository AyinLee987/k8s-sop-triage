"""Check the opt-in local pair planner against synthetic evidence and exact service identity."""

import json
from copy import deepcopy

import pytest
from test_service_targets_history import FRONT, history
from test_service_targets_projection import _page
from test_service_targets_requirements import _replace_page

from scripts import service_requirements as cli
from triage import (
    endpoint_overlap,
    query_review,
    service_preview,
    service_projection,
    service_requirements,
)


def _select(raw, *, call=2, through=None):
    original = deepcopy(raw)
    view = service_preview.preview(raw, call, FRONT, through=through)
    assert raw == original
    for v in ("private-", "192.0.2.", "8080", "tool_call_id", "9090"):
        assert v not in json.dumps(view)
    for draft in view["drafts"]:
        p = draft["arguments"]
        assert draft["name"] == "kubernetes_jq_query"
        assert p["namespace"] == "boutique" and query_review._valid_query("jq", p)
        assert (p["field_selector"] is None) != (p["label_selector"] is None)
    return view


def _missing(ports="partial"):
    p, d = _page()
    p["jq_expr"] = p["jq_expr"].replace(",p:.ports", "")
    del d["results"][0]["p"]
    return _replace_page(history(ports=ports), (p, d))


@pytest.mark.parametrize("name", sorted(service_projection._PORTS))
def test_both_fixed_resources_are_narrowed_to_one_literal_manifest_name(name):
    service = service_preview._request(name, "services")["arguments"]
    slices = service_preview._request(name, "endpointslices")["arguments"]
    assert service["field_selector"] == "metadata.name=" + name and service["label_selector"] is None
    assert slices["label_selector"] == "kubernetes.io/service-name=" + name and slices["field_selector"] is None
    assert name not in service["jq_expr"] and name not in slices["jq_expr"]
    shape, filtered = service_projection._projection(service["jq_expr"])
    assert not filtered and shape.fields["selector"] == ".spec.selector"
    assert set(service_projection._columns(shape.fields)) == {"name", "protocol", "port", "targetPort"}
    plan = endpoint_overlap._member_plan(slices["jq_expr"])[0]
    assert not plan.port_key and not service_requirements.missing_fields(plan)
    assert set(plan.endpoint_fields.values()) == {".addresses", ".conditions.ready"}


@pytest.mark.parametrize(
    "name", ["", "FRONTEND", "private-marker", "frontend,foo=bar", "frontend\n", "../frontend", [], True, None]
)
def test_untrusted_service_cannot_enter_an_argument_or_error(name):
    with pytest.raises(ValueError, match="cannot select") as caught:
        service_preview.preview(history(), 2, name)
    assert "private-marker" not in str(caught.value)
    with pytest.raises(ValueError):
        service_preview._request(name, "services")


def test_two_sides_are_independent_reads_never_a_patch_of_the_logged_query():
    both = _select(_missing())
    names = [p["arguments"]["kind"] for p in both["drafts"]]
    assert names == ["services", "endpointslices"]
    assert both["need"] == "both" and both["basis"] == [1]
    slice_only = _select(_missing("full"))
    service_only = _select(history(ports="absent"))
    assert slice_only["drafts"] == both["drafts"][1:]
    assert service_only["drafts"] == both["drafts"][:1]
    both["drafts"][0]["arguments"]["field_selector"] = "different"
    assert _select(_missing())["drafts"][0] == service_only["drafts"][0]


def test_the_same_selection_has_no_peek_at_a_later_service_or_an_earlier_hidden_page():
    raw = history("future", reverse=True)
    with pytest.raises(ValueError):
        _select(raw, call=1, through=1)
    earlier = _select(raw, call=1, through=2)
    assert earlier["basis"] == [] and len(earlier["drafts"]) == 1
    later = _select(raw, call=1)
    assert later["through"] == 3 and later["basis"] == [2] and later["drafts"] == []
    changed = history("future", ports="different", reverse=True)
    assert _select(changed, call=1, through=2) == earlier
    assert _select(changed, call=1)["need"] == "review_mapping"


@pytest.mark.parametrize(
    "raw", [history(swapped=True), history(ports="different"), history(app="cartservice"), history()]
)
def test_port_or_selector_disagreements_never_generate_a_rewrite(raw):
    result = _select(raw)
    assert not result["drafts"]
    if result["selector"] == "different":
        assert "选择器" in cli.preview_text("synthetic", result)


@pytest.mark.parametrize(
    "call,turn", [(1, 2), (2, 1), (3, 2), (True, 2), (2.0, 3), (2, 3.0), (2, 4), (2, False)]
)
def test_unknown_or_noninteger_coordinates_decline(call, turn):
    with pytest.raises(ValueError):
        _select(history(), call=call, through=turn)


def test_cli_requires_exact_run_page_and_service_and_does_not_send_a_request(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli.trajectory_cost, "DEFAULT", tmp_path)
    source = tmp_path / "FL02-r1.json"
    data = json.dumps(_missing())
    source.write_text(data, encoding="utf8")
    args = ["--run", "FL02-r1", "--preview", "--call", "2", "--service", FRONT]
    cli.main(args + ["--json"])
    assert json.loads(capsys.readouterr().out) == {"run": "FL02-r1", **_select(_missing())}
    cli.main(args)
    assert "未发送" in capsys.readouterr().out
    assert source.read_text(encoding="utf8") == data
    for invalid in (
        args[2:],
        args[:-2],
        args[:2] + args[3:],
        args + ["--through", "1"],
        args[:-1] + ["private-marker"],
    ):
        with pytest.raises(SystemExit) as exc:
            cli.main(invalid)
        assert exc.value.code == 2
        out = capsys.readouterr()
        assert not out.out and "private-marker" not in out.err
