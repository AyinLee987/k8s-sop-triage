import pytest

from scripts.fl_slice_supplement import alias_warning, extend

DIRECT = ".items[] | {ready: [.endpoints[]?.addresses[]?.ip]}"
VERSION = "discovery.k8s.io/v1"


@pytest.mark.parametrize(
    ("expr", "version", "want"),
    [
        (DIRECT, VERSION, True),
        (DIRECT.replace(".ip", ""), VERSION, True),
        (DIRECT.replace("ready", "addresses"), VERSION, False),
        (DIRECT.replace(".addresses[]?.ip", ".conditions.ready"), VERSION, False),
        (DIRECT.replace("{ready", "{ready: .metadata.name, ready"), VERSION, None),
        (DIRECT, "v1", None),
        (".items[] | {ready: .unknown}", VERSION, None),
    ],
)
def test_only_recognized_projections(expr, version, want):
    assert alias_warning(expr, version) is want


def test_add_at_most_one_structural_warning():
    assert extend("AR", True) == "AR"
    assert extend("A", True) == "AR"
    assert extend("A", False) == "A"
