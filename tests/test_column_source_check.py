from scripts import column_source_check as c


def test_requests_instead_of_limits_cannot_substitute():
    item = {
        "name": "frontend-abcdefgh",
        "containers": [{"name": "server", "cpu": "25m"}],
    }
    doc = {"rev": None, "created": None, "basis": None, "copies": None, "limit": 25}
    row = [[1, 1, 2], "frontend", 1, doc]
    expr = ".items[]|{name:.metadata.name,containers:[.spec.template.spec.containers[]|{name,cpu:.resources.requests.cpu}]}"
    assert c.classify([item], expr, [row]) == [[1, 1], [0, 0], [0, 0], [0, 0], [1, 0]]
    assert c.classify([item], expr.replace("requests", "limits"), [row])[-1] == [1, 1]


def test_source_coverage():
    result = c.verified()
    assert {k: x[0] for k, x in result["full"].items()} == {
        "name": 591,
        "created": 541,
        "copies": 412,
        "rev": 383,
        "limit": 306,
    }
    assert result["early"]["name"] == [506, 506]
    for part in result.values():
        assert all(n == verified for n, verified in part.values())
