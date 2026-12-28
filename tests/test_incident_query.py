"""Synthetic V4 frozen reads. No session directory, kubectl, or application data."""

import copy
import json

import pytest

from triage.incident_query import INSPECT, query, validate

KINDS = {
    "pods": "Pod",
    "deployments": "Deployment",
    "services": "Service",
    "replicasets": "ReplicaSet",
    "endpoints": "Endpoints",
    "endpointslices": "EndpointSlice",
    "events": "Event",
}
POD = "orders-6fc7b9ff54-4jgpl"
MAIN = "2026-04-12T10:02:11Z 请求 1\n2026-04-12T10:02:12Z received 2\n2026-04-12T10:02:13Z 请求 3"
SIDE = "2026-04-12T10:02:04Z 请求 [4]\n2026-04-12T10:02:05Z 请求 5"


@pytest.fixture
def source():
    ns = "private-shop"
    resources = {
        k: [
            {
                "metadata": {"namespace": ns, "name": POD if k == "pods" else "x.one"},
                "kind": kind,
            }
        ]
        for k, kind in KINDS.items()
    }
    resources["pods"][0]["spec"] = {
        "containers": [{"name": "server"}, {"name": "agent"}]
    }
    resources["services"].append(
        {
            "kind": "Service",
            "metadata": {"namespace": ns, "name": "x.ones"},
            "spec": {"label": "示例"},
        }
    )
    data = {
        "namespace": ns,
        "ticket": "班次记录",
        "start": "2026-04-12T10:00:00Z",
        "cut": "2026-04-12T10:12:00Z",
        "logs": {POD + " server": MAIN, POD + " agent": SIDE},
        "resources": resources,
    }
    # Deliberately scramble the log map relative to the container list.
    return json.loads(json.dumps(data, sort_keys=True))


def test_public_shape():
    assert INSPECT["name"] == "inspect"
    spec = INSPECT["inputSchema"]
    assert spec["required"] == ["command"] and not spec["additionalProperties"]
    assert {name: x["type"] for name, x in spec["properties"].items()} == {
        "command": "string",
        "include": "string",
        "skip": "integer",
        "take": "integer",
    }
    assert (
        INSPECT["annotations"]["readOnlyHint"]
        and not INSPECT["annotations"]["openWorldHint"]
    )


@pytest.mark.parametrize("kind", list(KINDS))
def test_object_query_and_no_mutation(source, kind):
    original = copy.deepcopy(source)
    assert validate(source) is None
    rows = source["resources"][kind]
    expected = [json.dumps(r, separators=(",", ":"), ensure_ascii=False) for r in rows]
    assert query(source, {"command": kind}) == (True, "\n".join(expected))
    for n, row in enumerate(rows):
        args = {"command": f"  {kind}   {row['metadata']['name']}  "}
        assert query(source, args) == (True, expected[n])
    assert query(source, {"command": f"{kind} missing"})[0] is False
    assert original == source


def test_filter_resource_and_empty_collection(source):
    args = {"command": "services", "include": "示例", "take": 1}
    ok, data = query(source, args)
    assert ok and json.loads(data) == source["resources"]["services"][1]
    source["resources"]["events"].clear()
    validate(source)
    assert query(source, {"command": "events"}) == (True, "(no rows)")
    assert query(source, {"command": "events x.one"})[0] is False


def test_all_containers_follow_spec_order(source):
    validate(source)
    assert query(source, {"command": f"logs {POD}"}) == (True, MAIN + "\n" + SIDE)
    assert query(source, {"command": f"logs {POD} server"}) == (True, MAIN)
    assert query(source, {"command": f"logs {POD} agent"}) == (True, SIDE)
    source["logs"][POD + " server"] = ""
    validate(source)
    assert query(source, {"command": f"logs {POD}"}) == (True, SIDE)
    assert query(source, {"command": f"logs {POD} server"}) == (True, "(no rows)")


@pytest.mark.parametrize(
    "opts,selected",
    [
        ({"include": "请求", "skip": 1, "take": 2}, [2, 3]),
        ({"include": "请求", "skip": -2, "take": 1}, [3]),
        ({"include": "请求", "skip": -10}, [0, 2, 3, 4]),
        ({"include": "[4]"}, [3]),
        ({"include": "Received"}, []),
        ({"include": "^2026"}, []),
        ({"include": "", "skip": -1}, [4]),
        ({"take": 0}, []),
        ({"take": -1}, []),
        ({"skip": 99}, []),
        ({"skip": -2, "take": 99}, [3, 4]),
    ],
)
def test_exact_bridge_semantics(source, opts, selected):
    lines = (MAIN + "\n" + SIDE).splitlines()
    data = "\n".join(lines[k] for k in selected)
    assert query(source, {"command": f"logs {POD}", **opts}) == (
        True,
        data or "(no rows)",
    )


@pytest.mark.parametrize(
    "command",
    [
        "",
        " ",
        "secrets",
        "PODS",
        "get pods",
        "pods x.one extra",
        "pods x",
        "services x.on",
        "pods --all-namespaces",
        "endpoints a/b",
        "logs",
        "logs orders",
        "logs -n private-shop",
        f"logs {POD} unknown",
        f"logs {POD} server --tail=1",
        "logs ../../a",
        "ticket",
        "done",
    ],
)
def test_scope_and_name_errors(source, command):
    ok, text = query(source, {"command": command, "take": 0})
    assert not ok and "no rows" not in text and source["ticket"] not in text


@pytest.mark.parametrize(
    "args",
    [
        None,
        [],
        {},
        {"command": 4},
        {"command": "pods", "skip": False},
        {"command": "pods", "include": None},
        {"command": "services", "take": "0"},
        {"command": "pods", "namespace": "other"},
        {"command": "events", "skip": 1.2},
    ],
)
def test_no_non_schema_types(source, args):
    assert not query(source, args)[0]


@pytest.mark.parametrize(
    "path,value",
    [
        (["logs"], {}),
        (["logs", POD + " agent"], None),
        (["logs", "other-pod server"], ""),
        (["resources", "other"], []),
        (["resources", "endpoints"], {}),
        (["resources", "services", 1, "metadata", "name"], "x.one"),
        (["resources", "pods", 0, "metadata", "namespace"], "foreign"),
        (["resources", "deployments", 0, "kind"], "Secret"),
        (["resources", "pods", 0, "spec", "containers"], []),
        (["resources", "pods", 0, "spec", "containers", 0, "name"], "agent"),
        (["ticket"], ""),
        (["namespace"], None),
        (["start"], "2026-12-01T00:00:00Z"),
        (["cut"], "not a time"),
        (["control"], {"host": "hidden"}),
    ],
)
def test_validate_rejects_wrong_scope_extra_material_or_missing_page(
    source, path, value
):
    obj = source
    for part in path[:-1]:
        obj = obj[part]
    obj[path[-1]] = value
    with pytest.raises(ValueError):
        validate(source)


def test_missing_required_collection(source):
    source["resources"].pop("events")
    with pytest.raises(ValueError):
        validate(source)
