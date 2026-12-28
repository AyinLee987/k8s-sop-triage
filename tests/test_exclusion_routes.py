"""Boundary and public arithmetic checks; no private logs are needed."""

import json
from copy import deepcopy

import pytest

from scripts import exclusion_routes as routes
from triage.request_sample import Completion


def completion(method="GET", path="/", status=200, ms=180, session="visitor"):
    return Completion(session, method, path, status, ms, 1000)


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    [
        ("GET", "/", "H"),
        ("GET", "/product/ABCDEF0123", "P"),
        ("GET", "/cart", "C"),
        ("POST", "/cart/checkout", "O"),
        ("POST", "/cart", None),
        ("GET", "/cart/checkout", None),
        ("GET", "/product/abcdef0123", None),
        ("GET", "/product/ABCDEF01234", None),
        ("GET", "/product/ABCDEF0123?x", None),
        ("GET", "/_healthz", None),
        ("HEAD", "/", None),
    ],
)
def test_exact_success_pages(method, path, expected):
    assert routes.route(completion(method, path)) == expected
    assert routes.route(completion(method, path, status=500)) is None
    assert routes.route(completion(method, path, status=302)) is None
    assert routes.route(completion(method, path, session="x-readiness-probe")) is None


def test_conflicts_and_identical_copies():
    a, b = completion(), completion(ms=179.99)
    rows = routes.counts(
        [
            [("a", a), ("b", a), ("c", b), ("d", None), ("e", a), ("f", a)],
            [
                ("a", b),
                ("b", a),
                ("c", b),
                ("d", b),
                ("e", None),
                ("f", completion(status=503)),
            ],
            [("a", a), ("d", b), ("e", a)],
        ]
    )
    assert rows == {"H": [1, 1], "P": [0, 0], "C": [0, 0], "O": [0, 0]}


def test_strict_objects_and_opaque_veto():
    report = {
        "root_causes": [{"object": "deployment/frontend"}],
        "not_causes": [
            {"object": "frontend, paymentservice, cartservice, adservice"},
            {"object": "paymentservice-1234"},
            {"object": "cartservice"},
            {"object": "svc/productcatalogservice"},
            {"object": "catalog-crawler"},
            {"object": "bogus"},
        ],
    }
    assert routes.exclusions(report) == (
        {"adservice": 0, "productcatalogservice": 3},
        2,
    )
    assert routes.exclusions(None) == ({}, 0)


def test_public_consistency():
    rows = json.loads(routes.LEDGER.read_text(encoding="utf-8"))
    assert routes.encode(rows) == routes.LEDGER.read_text(encoding="utf-8")
    score = routes.evaluate(rows)
    base = score["denominators"]
    assert base["multi"] + base["single"] + base["empty"] == base["trials"] == 24
    assert sum(s["trials"] for s in score["cases"].values()) == 24
    assert score["methods"]["all"]["checks"] == base["candidates"]
    for method, stats in score["methods"].items():
        assert stats["checks"] == sum(s[method] for s in score["cases"].values())
        assert stats["kept"] + stats["lost"] == base["target_positions"]
        assert stats["checks"] <= base["candidates"]
        assert stats["checks"] >= stats["kept"]
        assert all(
            set(r["choices"][method][0]) <= set(r["choices"]["all"][0])
            for r in score["details"].values()
        )
    assert len(score["prior"]["all"][0]) == 4


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("turn", False),
        ("opaque", -1),
        ("parsed", False),
        ("page_turns", [19]),
        ("fields", {"bad": 0}),
        ("prior", None),
        ("counts", {"C": [20, 100]}),
    ],
)
def test_reject_unbound_prior(key, value):
    rows = json.loads(routes.LEDGER.read_text(encoding="utf-8"))
    target = next(row for row in rows if row["prior"])
    target[key] = value
    with pytest.raises(ValueError):
        routes.validate(rows)


def test_decision_independent_of_target_labels(monkeypatch):
    rows = json.loads(routes.LEDGER.read_text(encoding="utf-8"))
    actual = routes.evaluate(deepcopy(rows))
    monkeypatch.setattr(routes, "TARGETS", {k: set() for k in routes.TARGETS})
    hidden = routes.evaluate(rows)
    assert actual["prior"] == hidden["prior"]
    for m in routes.METHODS:
        assert actual["methods"][m]["checks"] == hidden["methods"][m]["checks"]
        for name, record in hidden["details"].items():
            assert actual["details"][name]["choices"][m] == record["choices"][m]


def test_frozen_counts_and_negative_result():
    rows = json.loads(routes.LEDGER.read_text(encoding="utf-8"))
    (prior,) = (row for row in rows if row["prior"])
    assert prior["counts"] == {"H": [0, 2], "P": [0, 20], "C": [0, 16], "O": [0, 2]}
    score = routes.evaluate(rows)
    for method in routes.METHODS[1:]:
        assert score["prior"][method] == (score["prior"]["all"][0], "contrast")
    base = score["denominators"]
    assert (base["pages"], base["requests"], base["parsed"], base["multi"]) == (
        106,
        1637,
        20,
        9,
    )
    assert (
        base["target_positions"],
        base["operation_changes"],
        base["sensitivity_changes"],
    ) == (1, 0, 2)
    assert [score["methods"][m]["checks"] for m in routes.METHODS] == [
        38,
        38,
        36,
        36,
        35,
    ]
    assert score["methods"]["operation"]["ranked_without_target"] == 1
