"""No external interpreter required to test the fixed Service control matrix."""

import json

import pytest
from test_endpoint_overlap_review import _exchange

from scripts import service_pair_controls as controls
from triage import service_preview, service_projection


def _synthetic(name, kind, pages):
    params = controls._fixed(name, kind)
    assert service_preview._request(name, kind)["arguments"] == params
    service = kind == "services"
    results = []
    for page in pages:
        for obj in page:
            if service:
                results.append(
                    {
                        "name": obj["metadata"]["name"],
                        "selector": obj["spec"]["selector"],
                        "ports": obj["spec"]["ports"],
                    }
                )
            else:
                results.append(
                    {
                        "svc": obj["metadata"]["labels"]["kubernetes.io/service-name"],
                        "members": [
                            {"addresses": e["addresses"], "ready": e["conditions"].get("ready")}
                            for e in obj["endpoints"]
                        ],
                        "ports": [{k: p.get(k) for k in ("name", "port", "protocol")} for p in obj["ports"]],
                    }
                )
    data = {
        "total_items_processed": len(results),
        "matches_found": len(results),
        "results": results,
        "stderr": None,
        "notes": [],
        "scope": {
            "resource": kind,
            "api_version": "v1" if service else "discovery.k8s.io/v1",
            **{k: params[k] for k in ("namespace", "field_selector", "label_selector")},
        },
    }
    request, message, saved = _exchange(params, data, kind)
    return request["tool_calls"][0], message, saved


@pytest.mark.parametrize("name,mode,need,count", list(controls._matrix()))
def test_all_synthetic_controls_check_both_reply_orders(name, mode, need, count, monkeypatch):
    monkeypatch.setattr(controls, "_dispatch", lambda _api, _folder, _template, n, k, p: _synthetic(n, k, p))
    row, reads = controls._case(None, None, None, name, mode)
    assert row["selector"] == ("different" if mode == "selector" else "matches")
    assert (row["service"], row["need"], row["observed_matches"]) == (name, need, count)
    assert reads == (3 if mode == "second_page" else 2)
    assert "192.0.2" not in json.dumps(row)


def test_independent_reference_names_and_target_mapping():
    assert controls._PORTS == service_projection._PORTS
    assert controls._path("frontend", "services").endswith("fieldSelector=metadata.name%3Dfrontend")
    assert controls._path("frontend", "endpointslices").endswith(
        "labelSelector=kubernetes.io%2Fservice-name%3Dfrontend"
    )


@pytest.mark.parametrize("key", ["namespace", "field_selector", "jq_expr", "label_selector", "kind"])
def test_changed_assignments_never_reach_a_subprocess(key, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("unexpected interpreter")

    monkeypatch.setattr(controls.paged.subprocess, "run", unexpected)
    p = controls.queries._compact(controls._fixed("emailservice", "services"))
    p[key] = "private-other"
    with pytest.raises(ValueError):
        controls._reply(None, None, "emailservice", "services", [], p)


def test_cli_protects_existing_outputs_and_hides_private_upstream_errors(tmp_path, capsys, monkeypatch):
    def fail(*args):
        raise RuntimeError("private-marker")

    monkeypatch.setattr(controls, "reproduce", fail)
    dest = tmp_path / "control.json"
    args = ["--source", "not-used", "--jq", "not-used", "--out", str(dest)]
    with pytest.raises(SystemExit):
        controls.main(args)
    assert not dest.exists() and "private-marker" not in capsys.readouterr().err
    dest.write_bytes(b"kept")
    with pytest.raises(SystemExit):
        controls.main(args)
    assert dest.read_bytes() == b"kept"
