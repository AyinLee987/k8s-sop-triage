"""Offline manifest and startup checks with in-memory markers."""

import ast
from io import BytesIO
from types import SimpleNamespace

import pytest

from experiments.business import recovery_logs_pod, restart_owner_pod

NS = "sop-restart-abcdef012345"


@pytest.mark.parametrize(
    "mode, names",
    [
        ("main", ["server", "log-shipper"]),
        ("single", ["server"]),
        ("reverse", ["log-shipper", "server"]),
    ],
)
def test_preserve_isolation_and_trim_volumes(mode, names):
    ns, pod = recovery_logs_pod.render(NS, mode)
    expected_ns, pods = restart_owner_pod.render(NS, "log-shipper")
    base = pods[0]
    assert ns == expected_ns
    assert pod["metadata"]["name"] == recovery_logs_pod.NAME == "receipt-sample"
    base["metadata"]["name"] = "receipt-sample"
    spec = base["spec"]
    for field in ("containers", "volumes"):
        by_name = {value["name"]: value for value in spec[field]}
        spec[field] = [by_name[name] for name in names]
    for current, original in zip(
        pod["spec"]["containers"], spec["containers"], strict=True
    ):
        assert current["command"][:-1] == ["python", "-I", "-S", "-B", "-u", "-c"]
        assert current["command"][-1] != original["command"][-1]
        original["command"][-1] = current["command"][-1]
    assert pod == base


@pytest.mark.parametrize("mode", [None, False, [], "both", "Main", "main\n", ""])
def test_rejects_other_modes(mode):
    with pytest.raises(ValueError):
        recovery_logs_pod.render(NS, mode)


@pytest.mark.parametrize("namespace", [None, "default", NS[:-1], NS + "\n", NS.upper()])
def test_rejects_other_namespaces(namespace):
    with pytest.raises(ValueError):
        recovery_logs_pod.render(namespace, "single")


def _simulate(program, markers):
    # Only the fixed inline program is evaluated. No files, imports or real sleeps.
    events = []

    def mark(path, mode):
        assert path in ("/state/BUSINESS_EXIT_1", "/state/BUSINESS_EXIT_2")
        assert mode == "x"
        if path in markers:
            raise FileExistsError
        markers.add(path)
        return BytesIO()

    tree = ast.parse(program)
    assert ast.unparse(tree.body.pop(0)) == "import time"
    scope = {
        "__builtins__": {
            "FileExistsError": FileExistsError,
            "SystemExit": SystemExit,
            "open": mark,
            "print": events.append,
        },
        "time": SimpleNamespace(sleep=events.append),
    }
    try:
        exec(compile(tree, "<offline startup>", "exec"), scope)  # noqa: S102
    except SystemExit as stop:
        events.append(stop.code)
    return events


@pytest.mark.parametrize("mode", ["main", "single", "reverse"])
def test_each_container_has_its_own_startup_sequence(mode):
    _, pod = recovery_logs_pod.render(NS, mode)
    for container in pod["spec"]["containers"]:
        markers = set()
        starts = [_simulate(container["command"][-1], markers) for _ in range(4)]
        if container["name"] == "server":
            assert starts == [
                ["BUSINESS_EXIT_1", 1.5, 17],
                ["BUSINESS_EXIT_2", 1.5, 17],
                ["BUSINESS_RECOVERED", 200],
                ["BUSINESS_RECOVERED", 200],
            ]
            assert len(markers) == 2
        else:
            assert starts == [["HELPER_RUNNING", 200]] * 4
            assert not markers
