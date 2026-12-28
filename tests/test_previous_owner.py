"""Exercise previous-log selection without access to any live or saved Pod."""

from copy import deepcopy

import pytest

from triage.previous_owner import select_owner, stable_owner


def _cid(char):
    return "containerd://" + char * 64


def _pod():
    rows = []
    for name, current, count in [("audit", "a", 0), ("api", "b", 2)]:
        rows.append(
            {
                "name": name,
                "ready": True,
                "started": True,
                "state": {"running": {}},
                "containerID": _cid(current),
                "restartCount": count,
                "lastState": {"terminated": {"containerID": _cid("c"), "exitCode": 17}}
                if count
                else {},
            }
        )
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": "pod.1",
            "namespace": "ns",
            "uid": "uid",
            "resourceVersion": "23",
        },
        "spec": {"containers": [{"name": "api"}, {"name": "audit"}]},
        "status": {"phase": "Running", "containerStatuses": rows},
    }


@pytest.mark.parametrize("name", ["api", "audit"])
@pytest.mark.parametrize("reverse", [False, True])
def test_owner_by_name_independent_of_order(name, reverse):
    pod = _pod()
    rows = pod["status"]["containerStatuses"]
    rows[0]["name"], rows[1]["name"] = ({"api", "audit"} - {name}).pop(), name
    if reverse:
        rows.reverse()
    before = deepcopy(pod)
    assert select_owner(pod) == name
    assert stable_owner(before, pod, name)
    assert not stable_owner(before, pod, "unknown")
    assert pod == before


def _reject(pod):
    assert select_owner(pod) is None
    assert not stable_owner(_pod(), pod, "api")
    assert not stable_owner(pod, _pod(), "api")
    assert not stable_owner(pod, pod, None)


@pytest.mark.parametrize("bad", [None, [], "Pod", {}, True])
def test_invalid_snapshot(bad):
    _reject(bad)


@pytest.mark.parametrize("key,value", [("kind", "PodList"), ("apiVersion", "v2")])
def test_non_pod_resource(key, value):
    pod = _pod()
    pod[key] = value
    _reject(pod)


def test_exit_code_type_and_successful_exit():
    pod = _pod()
    last = pod["status"]["containerStatuses"][1]["lastState"]["terminated"]
    last["exitCode"] = False
    _reject(pod)
    last["exitCode"] = 0
    assert select_owner(pod) == "api"


@pytest.mark.parametrize(
    "path",
    [
        "apiVersion",
        "kind",
        "metadata",
        "spec",
        "status",
        "metadata.namespace",
        "metadata.uid",
        "metadata.name",
        "metadata.resourceVersion",
        "spec.containers",
        "status.phase",
        "status.containerStatuses",
    ],
)
def test_missing_or_null(path):
    pod = _pod()
    obj = pod
    *parents, key = path.split(".")
    for parent in parents:
        obj = obj[parent]
    del obj[key]
    _reject(pod)
    obj[key] = None
    _reject(pod)


@pytest.mark.parametrize(
    ("part", "key", "bad"),
    [
        ("metadata", "deletionTimestamp", "2025-01-01T00:00:00Z"),
        ("metadata", "deletionGracePeriodSeconds", 0),
        ("metadata", "uid", ""),
        ("metadata", "name", "bad/name"),
        ("metadata", "namespace", " ns"),
        ("metadata", "resourceVersion", 23),
        ("spec", "initContainers", [{"name": "extra"}]),
        ("spec", "ephemeralContainers", [{"name": "extra"}]),
        ("status", "initContainerStatuses", [{}]),
        ("status", "ephemeralContainerStatuses", [{}]),
        ("status", "phase", "Pending"),
    ],
)
def test_wrong_scope(part, key, bad):
    pod = _pod()
    pod[part][key] = bad
    _reject(pod)


@pytest.mark.parametrize("where", ["spec", "status"])
@pytest.mark.parametrize(
    "bad", [{}, None, {"name": "other"}, {"name": []}, {"name": "a.b"}]
)
def test_container_sets(where, bad):
    pod = _pod()
    pair = pod[where]["containers" if where == "spec" else "containerStatuses"]
    item = pair.pop()
    _reject(pod)
    pair.extend([item, bad])
    _reject(pod)
    pair.pop()
    pair[1]["name"] = pair[0]["name"]
    _reject(pod)
    pair[1] = bad
    _reject(pod)


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize(
    ("key", "bad"),
    [
        ("ready", 1),
        ("ready", False),
        ("started", 1),
        ("started", False),
        ("state", {"running": {}, "waiting": {}}),
        ("state", {"terminated": {}}),
        ("state", {"running": None}),
        ("lastState", {"waiting": {}}),
        ("restartCount", True),
        ("restartCount", False),
        ("restartCount", "1"),
        ("restartCount", -1),
        ("restartCount", 1.0),
        ("restartCount", 2**31),
        ("containerID", []),
        ("containerID", _cid("A")),
        ("containerID", _cid("c")),
        ("containerID", _cid("a")[:-1]),
        ("containerID", _cid("d") + "\n"),
    ],
)
def test_malformed_status(index, key, bad):
    pod = _pod()
    row = pod["status"]["containerStatuses"][index]
    del row[key]
    _reject(pod)
    row[key] = bad
    _reject(pod)


@pytest.mark.parametrize(
    "terminated",
    [
        None,
        {},
        {"containerID": _cid("a")},
        {"containerID": _cid("b")},
        {"containerID": "docker://" + "d" * 64},
    ],
)
def test_bad_previous_id(terminated):
    pod = _pod()
    pod["status"]["containerStatuses"][1]["lastState"] = {"terminated": terminated}
    _reject(pod)


def test_ambiguous_or_contradictory_history():
    pod = _pod()
    zero, owner = pod["status"]["containerStatuses"]
    owner["containerID"] = zero["containerID"]
    _reject(pod)
    owner["containerID"] = _cid("b")
    zero["lastState"] = {"terminated": {"containerID": _cid("d")}}
    _reject(pod)
    zero["restartCount"] = 1
    _reject(pod)
    zero["lastState"] = {}
    _reject(pod)
    zero["restartCount"] = 0
    owner["lastState"] = {}
    _reject(pod)
    owner["restartCount"] = 0
    _reject(pod)


@pytest.mark.parametrize("key", ["uid", "name", "namespace", "resourceVersion"])
def test_changed_identity(key):
    after = _pod()
    after["metadata"][key] += "2"
    assert select_owner(after) == "api"
    assert not stable_owner(_pod(), after, "api")


def test_reject_changed_state_or_declaration_even_if_name_matches():
    for change in (
        lambda pod: pod["spec"]["containers"].reverse(),
        lambda pod: pod["status"]["containerStatuses"][0].update(containerID=_cid("d")),
        lambda pod: pod["status"]["containerStatuses"][1].update(restartCount=3),
        lambda pod: pod["status"]["containerStatuses"][1]["lastState"][
            "terminated"
        ].update(containerID=_cid("d")),
    ):
        after = _pod()
        change(after)
        assert select_owner(after) == "api"
        assert not stable_owner(_pod(), after, "api")
