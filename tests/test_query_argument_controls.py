"""Only fixed synthetic inputs; never dispatch a query or execute external tools."""

import json
from unittest.mock import Mock

import pytest

from scripts import query_argument_controls as controls


@pytest.mark.parametrize(
    "kind,field,value", [("table", "filter_pattern", "Pending|Failed"), ("jq", "label_selector", "tier=demo")]
)
@pytest.mark.parametrize("changed", [False, True])
def test_only_the_fixed_value_loses_quotes(kind, field, value, changed):
    params = controls._params(kind, changed=changed)
    broken = controls._broken(kind, different=changed)
    with pytest.raises(json.JSONDecodeError):
        json.loads(broken)
    assert broken.replace(value, json.dumps(value)) == json.dumps(params)
    compact = controls._compact(params)
    assert compact == {k: v for k, v in params.items() if v is not None}
    assert compact["kind"] == "pods" and compact["namespace"] == "boutique"
    assert compact[field] == value
    argv, data = controls._fixture(kind, compact, True)
    if kind == "table":
        assert argv[-6:] == ["get", "pods", "-n", "boutique", "-o", "custom-columns=" + compact["columns"]]
        assert data.startswith("PHASE\n" if changed else "NAME PHASE\n")
    else:
        url = "/api/v1/namespaces/boutique/pods?limit=500&labelSelector=tier%3Ddemo"
        assert argv == ["api-resources", "--no-headers", "get", "--raw", url]
        assert json.loads(data)["items"][0]["status"]["phase"] == "Pending"


def test_empty_params_are_distinct_from_an_unscoped_pod_query():
    argv, data = controls._fixture("table", {}, False)
    assert argv == ["get", "", "--all-namespaces", "-o", "custom-columns="] and not data
    assert controls._fixture("jq", {}, False)[0] == ["api-resources", "--no-headers"]
    with pytest.raises(ValueError):
        controls._params("history")


@pytest.mark.parametrize("kind,projection", [("table", "columns"), ("jq", "jq_expr")])
def test_reject_arbitrary_scope_projection_and_history(kind, projection):
    params = controls._compact(controls._params(kind))
    for patch in ({"namespace": ""}, {"kind": "nodes"}, {projection: ".metadata"}, {"messages": []}):
        with pytest.raises(ValueError):
            controls._fixture(kind, params | patch, True)


@pytest.mark.parametrize("failure", ["existing", "history", "missing", "invalid"])
def test_cli_fails_closed(failure, tmp_path, monkeypatch, capsys):
    source, jq, out = (tmp_path / p for p in ("source", "jq", "out"))
    args = ["--source", str(source), "--jq", str(jq), "--out", str(out)]
    error = FileNotFoundError if failure == "missing" else ValueError
    run = Mock(side_effect=error("private-marker"))
    monkeypatch.setattr(controls, "reproduce", run)
    if failure == "existing":
        out.write_bytes(b"existing")
    if failure == "history":
        args.extend(["--history", "trace"])
    with pytest.raises(SystemExit) as exc:
        controls.main(args)
    captured = capsys.readouterr()
    assert exc.value.code == 2 and not captured.out and "private-marker" not in captured.err
    assert out.read_bytes() == b"existing" if failure == "existing" else not out.exists()
    if failure in ("existing", "history"):
        run.assert_not_called()
    else:
        run.assert_called_once_with(source, jq)
